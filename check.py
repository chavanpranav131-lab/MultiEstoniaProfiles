"""
Estonian MFA booking monitor - v10.6 (Availability History Removed, Backend 500 Resilience & Startup Retries, Hybrid Local ONNX + 2Captcha Fallback, Page 1 Render Polish, 150ms Page 3 Loop, Single-Sweep JS Calendar, Live Dashboard Telemetry, Page 3 Screenshots Preserved)
"""
import os, re, sys, threading, time, requests
from urllib.parse import unquote, urlsplit
from collections import deque
from twocaptcha import TwoCaptcha
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

try:
    from local_captcha import LocalCaptchaSolver
except Exception as _imp_exc:
    LocalCaptchaSolver = None
    print(f"[CAPTCHA] local_captcha import skipped ({_imp_exc}); using 2Captcha only.")

TOKEN = os.environ["TG_TOKEN"]
CHAT_IDS = [c.strip() for c in os.environ["TG_CHAT_ID"].split(",") if c.strip()]
TWOCAPTCHA_API_KEY = os.environ["TWOCAPTCHA_API_KEY"]
TEST_MODE = os.environ.get("TEST_MODE") == "1"
AUTOFILL = os.environ.get("AUTOFILL", "1") == "1"
CITY = os.environ.get("CITY", "New Delhi")
SERVICE_MATCH = os.environ.get("SERVICE_MATCH", "Long-stay")
NOTE_TEXT = os.environ.get("NOTE_TEXT", "Long-stay visa (D-visa) application")
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", "19800"))
INTERVAL = float(os.environ.get("INTERVAL_SECONDS", "1"))
REALERT = int(os.environ.get("REALERT_SECONDS", "900"))
LOCAL_CONF_THRESHOLD = float(os.environ.get("LOCAL_CONF_THRESHOLD", "0.45"))
MAX_BACKEND_FAILS = int(os.environ.get("MAX_BACKEND_FAILS", "5"))
URL = "https://broneering.mfa.ee/en/"
BACKEND_URL = os.environ["BACKEND_URL"].rstrip("/")
API_SECRET = os.environ["API_SECRET"]
PROFILE_ID = os.environ["PROFILE_ID"]
ACTIVE_RUN_ID = os.environ.get("GITHUB_RUN_ID")
API = f"https://api.telegram.org/bot{TOKEN}"

# Keep workflow flags in 'debug' so GitHub Actions detects booked.flag / stopped.flag reliably;
# use RAM-backed /dev/shm for zero-latency temporary CAPTCHA image I/O.
FLAG_DIR = "debug"
OUT = "/dev/shm/estonia_debug" if os.path.isdir("/dev/shm") else "debug"
os.makedirs(FLAG_DIR, exist_ok=True)
os.makedirs(OUT, exist_ok=True)

solver = TwoCaptcha(TWOCAPTCHA_API_KEY, pollingInterval=1)

local_solver = None
if LocalCaptchaSolver is not None:
    try:
        _base_dir = os.path.dirname(os.path.abspath(__file__))
        local_solver = LocalCaptchaSolver(
            model_path=os.path.join(_base_dir, "models", "captcha_model.onnx"),
            charset_path=os.path.join(_base_dir, "models", "charset.json"),
        )
        print(f"[CAPTCHA] Local ONNX solver loaded (conf threshold={LOCAL_CONF_THRESHOLD:.2f}).")
    except Exception as _onnx_exc:
        local_solver = None
        print(f"[CAPTCHA] Local ONNX solver unavailable ({_onnx_exc}); using 2Captcha only.")

PROFILE = {}
LAST_PROFILE_CHECK = 0.0
BACKEND_FAIL_COUNT = 0
LIVE_LOG_BUFFER = deque(maxlen=40)
LIVE_LOG_LOCK = threading.Lock()
STATUS_UPDATE_LOCK = threading.Lock()
ROLE = "MASTER"
DATES_OPEN = False
CURRENT_STAGE = "STARTING"
CAPTCHA_ARMED = False
LAST_POLL_MS = None
telegram_failed = False
upload_threads = []


def set_telemetry(stage=None, captcha_armed=None, poll_ms=None):
    global CURRENT_STAGE, CAPTCHA_ARMED, LAST_POLL_MS
    if stage is not None:
        CURRENT_STAGE = stage
    if captcha_armed is not None:
        CAPTCHA_ARMED = bool(captcha_armed)
    if poll_ms is not None:
        LAST_POLL_MS = int(poll_ms)


class LiveLogStream:
    def __init__(self, stream):
        self.stream = stream
        self.pending = ""

    def write(self, text):
        written = self.stream.write(text)
        if text:
            with LIVE_LOG_LOCK:
                self.pending += text
                lines = self.pending.splitlines(keepends=True)
                self.pending = ""
                for line in lines:
                    if line.endswith(("\n", "\r")):
                        LIVE_LOG_BUFFER.append(line.rstrip("\r\n"))
                    else:
                        self.pending = line[-2000:]
                if len(self.pending) > 2000:
                    self.pending = self.pending[-2000:]
        return written

    def flush(self):
        return self.stream.flush()

    def isatty(self):
        return self.stream.isatty()

    @property
    def encoding(self):
        return self.stream.encoding


if not isinstance(sys.stdout, LiveLogStream):
    sys.stdout = LiveLogStream(sys.stdout)


def current_live_logs():
    with LIVE_LOG_LOCK:
        lines = list(LIVE_LOG_BUFFER)
        if sys.stdout.pending:
            lines.append(sys.stdout.pending)
    return "\n".join(lines)[-8000:]


class MonitoringStopped(Exception):
    pass


class NoDatesAvailable(Exception):
    pass


class SessionExpired(Exception):
    pass


class WafBlocked(Exception):
    pass


def backend_headers():
    return {"Authorization": f"Bearer {API_SECRET}"}


def profile_stagger_seconds() -> float:
    # Tight 0.0s..2.0s micro-stagger so all profiles enter concurrently without burst collision
    digits = re.sub(r"\D", "", PROFILE_ID)
    idx = int(digits) if digits else sum(ord(c) for c in PROFILE_ID)
    return float((idx % 5) * 0.5)


def load_backend_profile():
    response = requests.get(
        f"{BACKEND_URL}/api/profile",
        headers=backend_headers(),
        params={"id": PROFILE_ID},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()

    profile = payload.get("profile")
    if not payload.get("enabled") or not profile or profile.get("status") != "RUNNING":
        return False

    global CITY, SERVICE_MATCH, NOTE_TEXT, ROLE, DATES_OPEN
    ROLE = payload.get("role", "MASTER")
    DATES_OPEN = bool(payload.get("dates_open", False))
    CITY = profile.get("city") or CITY
    SERVICE_MATCH = profile.get("service_match") or SERVICE_MATCH
    NOTE_TEXT = profile.get("note_text") or NOTE_TEXT
    PROFILE["first name"] = profile.get("first_name", "")
    PROFILE["surname"] = profile.get("surname", "")
    PROFILE["date of birth"] = profile.get("dob", "")
    PROFILE["phone"] = profile.get("phone", "")
    PROFILE["e-mail"] = profile.get("email", "")
    PROFILE["visa application number"] = profile.get("visa_app_no", "")
    return True


def ensure_profile_running():
    global LAST_PROFILE_CHECK, BACKEND_FAIL_COUNT
    if time.monotonic() - LAST_PROFILE_CHECK < 60:
        return
    try:
        if not load_backend_profile():
            raise MonitoringStopped(f"Profile {PROFILE_ID} is no longer RUNNING.")
        BACKEND_FAIL_COUNT = 0
        LAST_PROFILE_CHECK = time.monotonic()
    except requests.RequestException as exc:
        BACKEND_FAIL_COUNT += 1
        print(f"Backend profile check failed ({BACKEND_FAIL_COUNT}/{MAX_BACKEND_FAILS}): {exc}")
        if BACKEND_FAIL_COUNT >= MAX_BACKEND_FAILS:
            raise
        # Retry in 15s without interrupting Page 3 polling
        LAST_PROFILE_CHECK = time.monotonic() - 45


def broadcast_dates_open():
    def _send():
        try:
            response = requests.post(
                f"{BACKEND_URL}/api/city/dates-open",
                headers=backend_headers(),
                json={
                    "city": CITY,
                    "service_match": SERVICE_MATCH,
                    "profile_id": PROFILE_ID,
                },
                timeout=10,
            )
            response.raise_for_status()
            print(
                f"[{time.strftime('%H:%M:%S')}] Broadcast dates-open signal "
                f"for {CITY} / {SERVICE_MATCH}."
            )
        except Exception as exc:
            print(f"Could not broadcast available dates: {exc}")

    upload_threads[:] = [th for th in upload_threads if th.is_alive()]
    t = threading.Thread(target=_send, daemon=True)
    t.start()
    upload_threads.append(t)


def update_backend_status(
    status,
    error_message=None,
    event_type=None,
    message=None,
):
    body = {
        "id": PROFILE_ID,
        "status": status,
        "active_run_id": ACTIVE_RUN_ID,
        "live_logs": current_live_logs(),
        "current_stage": CURRENT_STAGE,
        "captcha_armed": CAPTCHA_ARMED,
        "poll_ms": LAST_POLL_MS,
        "error_message": error_message,
        "event_type": event_type,
        "message": message,
    }
    with STATUS_UPDATE_LOCK:
        try:
            response = requests.post(
                f"{BACKEND_URL}/api/profile/status",
                headers=backend_headers(),
                json=body,
                timeout=30,
            )
            response.raise_for_status()
        except requests.HTTPError as exc:
            if status == "RUNNING" and exc.response is not None and exc.response.status_code == 409:
                raise MonitoringStopped(f"Profile {PROFILE_ID} is no longer RUNNING.") from exc
            print(f"Could not update backend status to {status}: {exc}")
        except requests.RequestException as exc:
            print(f"Could not update backend status to {status}: {exc}")


def publish_live_logs(stop_event):
    while not stop_event.wait(8):
        try:
            update_backend_status("RUNNING")
        except MonitoringStopped:
            return


def notify(msg):
    global telegram_failed
    for cid in CHAT_IDS:
        try:
            r = requests.post(f"{API}/sendMessage", data={"chat_id": cid, "text": msg[:4000]}, timeout=30)
            if r.status_code != 200:
                print("Telegram REJECTED:", r.json().get("description"))
                telegram_failed = True
        except Exception as e:
            print("Telegram error:", e)
            telegram_failed = True


def _upload_photo_worker(data: bytes, caption: str, stage: str):
    for cid in CHAT_IDS:
        try:
            requests.post(
                f"{API}/sendPhoto",
                data={"chat_id": cid, "caption": caption[:1000]},
                files={"photo": ("img.png", data)},
                timeout=60,
            )
        except Exception as e:
            print("sendPhoto error:", e)

    try:
        response = requests.post(
            f"{BACKEND_URL}/api/profile/screenshot",
            headers=backend_headers(),
            data={
                "profile_id": PROFILE_ID,
                "stage": stage,
                "caption": caption[:250],
            },
            files={"photo": ("screenshot.png", data, "image/png")},
            timeout=60,
        )
        response.raise_for_status()
    except Exception as exc:
        print(f"Backend screenshot upload failed: {exc}")


def send_photo(data: bytes, caption: str, stage: str = "general", blocking: bool = False):
    if blocking:
        _upload_photo_worker(data, caption, stage)
        return
    upload_threads[:] = [th for th in upload_threads if th.is_alive()]
    t = threading.Thread(target=_upload_photo_worker, args=(data, caption, stage), daemon=True)
    t.start()
    upload_threads.append(t)


def create_fast_context(browser):
    major_ver = browser.version.split(".")[0] if getattr(browser, "version", "") else "131"
    context_kwargs = {
        "viewport": {"width": 1280, "height": 1600},
        "locale": "en-US",
        "user_agent": (
            f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major_ver}.0.0.0 Safari/537.36"
        ),
        "extra_http_headers": {
            "Accept-Language": "en-US,en;q=0.9",
        },
    }
    proxy_url = os.environ.get("PROXY_URL", "").strip()
    if proxy_url:
        parsed = urlsplit(proxy_url)
        host_port = f"{parsed.hostname}:{parsed.port}" if parsed.port else parsed.hostname
        proxy_cfg = {"server": f"{parsed.scheme}://{host_port}"}
        if parsed.username:
            proxy_cfg["username"] = unquote(parsed.username)
        if parsed.password:
            proxy_cfg["password"] = unquote(parsed.password)
        context_kwargs["proxy"] = proxy_cfg

    context = browser.new_context(**context_kwargs)
    context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
    )
    context.set_default_timeout(15000)
    page = context.new_page()

    def handle_route(route):
        if route.request.resource_type in ("font", "media"):
            route.abort()
        else:
            route.continue_()

    page.route("**/*", handle_route)
    return context, page


def get_services(page, city):
    sel = page.locator("#broneering_esindus")
    label = None
    for opt in sel.locator("option").all_inner_texts():
        if city.lower() in opt.lower():
            label = opt.strip()
            break
    if label is None:
        print(f"Representation containing '{city}' not found in dropdown.")
        return None

    try:
        with page.expect_response(lambda r: "broneering" in r.url and r.status == 200, timeout=5000):
            sel.select_option(label=label)
        page.wait_for_timeout(60)
    except Exception:
        sel.select_option(label=label)
        for _ in range(12):
            page.wait_for_timeout(150)
            opts = [o.strip() for o in page.locator("#broneering_toiming option").all_inner_texts()]
            if [o for o in opts if o]:
                break

    opts = [o.strip() for o in page.locator("#broneering_toiming option").all_inner_texts()]
    return [o for o in opts if o]


def fill_page2_instant(page, profile_dict):
    """Populates all 6 Page 2 fields in one ~15ms JS evaluation instead of 6 sequential round-trips."""
    ordered_values = [
        str(profile_dict["first name"]),
        str(profile_dict["surname"]),
        str(profile_dict["date of birth"]),
        str(profile_dict["phone"]),
        str(profile_dict["e-mail"]),
        str(profile_dict["visa application number"]),
    ]
    if any(not v for v in ordered_values):
        raise RuntimeError("Missing required profile field value for Page 2.")

    filled_count = page.evaluate(
        """(vals) => {
            const inputs = Array.from(
                document.querySelectorAll("input[type='text'], input[type='email'], input[type='tel'], input:not([type])")
            ).filter(el => el.offsetParent !== null);
            if (inputs.length < vals.length) return inputs.length;
            vals.forEach((val, idx) => {
                const el = inputs[idx];
                el.focus();
                el.value = val;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.blur();
            });
            return vals.length;
        }""",
        ordered_values,
    )
    if filled_count < len(ordered_values):
        raise RuntimeError(f"Expected 6 Page 2 inputs, found {filled_count}.")


def captcha_input(page):
    loc = page.get_by_label(re.compile("following code", re.I))
    if loc.count() == 0:
        loc = page.locator("input[name*='captcha' i], input[id*='captcha' i]")
    if loc.count() == 0:
        loc = page.locator(".captcha-row input, tr:has(img[src*='captcha']) input, table input[type='text']").last
    return loc.first


def captcha_image(page):
    loc = page.locator("img[src*='captcha' i], img[id*='captcha' i], img[alt*='captcha' i]")
    if loc.count() == 0:
        loc = captcha_input(page).locator("xpath=preceding::img[1]")
    return loc.first


def refresh_captcha_fast(page):
    """Clicks 'Uuenda' and waits only until the new CAPTCHA image pixels finish loading (~150-300ms)."""
    refresh_btn = page.get_by_role("button", name=re.compile("Uuenda|refresh|reload", re.I))
    if refresh_btn.count() == 0:
        return
    img_el = captcha_image(page)
    old_src = img_el.get_attribute("src") or ""
    refresh_btn.first.click()
    try:
        page.wait_for_function(
            """([img, prev]) => img && img.complete && img.naturalWidth > 0 && (img.getAttribute('src') || '') !== prev""",
            arg=[img_el.element_handle(), old_src],
            timeout=3000,
        )
    except Exception:
        page.wait_for_timeout(350)


def solve_captcha_bytes_with_2captcha(png_bytes: bytes, stage: str):
    captcha_path = f"{OUT}/captcha_{PROFILE_ID}_{stage}_{int(time.time() * 1000)}.png"
    with open(captcha_path, "wb") as f:
        f.write(png_bytes)
    try:
        result = solver.normal(captcha_path, caseSensitive=1)
        code = result.get("code", "").strip()
        cid = result.get("captchaId")
        print(f"[{stage}] 2Captcha solved text: '{code}' (ID: {cid})")
        return code, cid
    finally:
        try:
            os.remove(captcha_path)
        except OSError:
            pass


def solve_captcha_bytes_hybrid(png_bytes: bytes, stage: str, attempt: int = 1):
    """
    Hybrid solver: tries local ONNX model first on attempts 1 & 2 (~10ms, $0),
    then automatically falls back to 2Captcha on low confidence, wrong length, error, or attempt >= 3.
    Returns: (code, captcha_id_or_none, source)
    """
    if local_solver is not None and attempt <= 2:
        try:
            pred, conf, ms = local_solver.solve(png_bytes)
            if len(pred) == 6 and conf >= LOCAL_CONF_THRESHOLD:
                print(f"[{stage}] LOCAL solved '{pred}' (conf={conf:.2f}, {ms:.1f}ms)")
                return pred, None, "LOCAL"
            print(
                f"[{stage}] LOCAL low confidence '{pred}' (conf={conf:.2f}, {ms:.1f}ms) "
                "-> falling back to 2Captcha"
            )
        except Exception as exc:
            print(f"[{stage}] LOCAL solver error ({exc}) -> falling back to 2Captcha")

    code, cid = solve_captcha_bytes_with_2captcha(png_bytes, stage)
    return code, cid, "2CAPTCHA"


def solve_captcha_hybrid(page, stage, attempt=1, settle_ms=100):
    try:
        if settle_ms > 0:
            page.wait_for_timeout(settle_ms)
        img_el = captcha_image(page)
        try:
            page.wait_for_function(
                "img => img && img.complete && img.naturalWidth > 0",
                arg=img_el.element_handle(),
                timeout=2000,
            )
        except Exception:
            pass
        png_bytes = img_el.screenshot()
        captcha_text, captcha_id, source = solve_captcha_bytes_hybrid(png_bytes, stage, attempt=attempt)

        if len(captcha_text) >= 3:
            captcha_input(page).fill(captcha_text)
            return captcha_text, captcha_id, source
        else:
            if captcha_id:
                try:
                    solver.report(captcha_id, False)
                except Exception:
                    pass
            refresh_captcha_fast(page)
    except Exception as e:
        print(f"CAPTCHA solver error on {stage}: {e}")
    return None, None, "NONE"


def click_next(page, name_pat="next page|book the appointment", wait_ms=150):
    btn = page.get_by_role("button", name=re.compile(name_pat, re.I)).first
    try:
        with page.expect_navigation(wait_until="domcontentloaded", timeout=15000):
            btn.click()
    except Exception:
        page.wait_for_load_state("domcontentloaded")
    if wait_ms > 0:
        page.wait_for_timeout(wait_ms)


def is_page3_ready(page):
    if page.locator("#broneering_esindus").count() > 0 and page.locator("#broneering_esindus").first.is_visible():
        return False
    book_btn = page.get_by_role("button", name=re.compile("book the appointment", re.I))
    return book_btn.count() > 0 and book_btn.first.is_visible()


def fill_page3_note(page):
    try:
        note = page.get_by_label(re.compile("specifying information", re.I))
        if note.count() == 0:
            note = page.locator("textarea")
        if note.count() > 0 and not note.first.input_value().strip():
            note.first.fill(NOTE_TEXT[:250])
    except Exception:
        pass


def pick_first_slot(page, max_forward_months=2):
    """
    Scans every visible selectable date across current + next `max_forward_months` months.
    If a selectable date has 0 free time slots, immediately checks the next selectable date.
    """
    day_selectors = [
        ".flatpickr-day:not(.flatpickr-disabled):not(.prevMonthDay):not(.nextMonthDay)",
        "td[data-handler='selectDay']:not(.ui-state-disabled)",
        ".ui-datepicker-calendar td:not(.ui-state-disabled):not(.ui-datepicker-other-month) a",
        ".datepicker-days td.day:not(.disabled):not(.old):not(.new)",
        "td.available, td.enabled, .day.available",
    ]
    next_month_selectors = [
        ".flatpickr-next-month:not(.flatpickr-disabled)",
        ".ui-datepicker-next:not(.ui-state-disabled)",
        ".datepicker-days th.next:not(.disabled)",
        "span.flatpickr-next-month",
        "xpath=//div[contains(@class,'flatpickr-months') or contains(@class,'datepicker')]//*[normalize-space(text())='>']",
    ]

    any_day_clicked = False
    for month_offset in range(max_forward_months + 1):
        day_count = page.evaluate(
            """(selectors) => {
                for (const sel of selectors) {
                    const visible = Array.from(document.querySelectorAll(sel)).filter((el) => {
                        const rect = el.getBoundingClientRect();
                        return el.offsetParent !== null && rect.width > 0 && rect.height > 0;
                    });
                    if (visible.length > 0) return visible.length;
                }
                return 0;
            }""",
            day_selectors,
        )

        for day_idx in range(day_count):
            clicked = page.evaluate(
                """([selectors, targetIdx]) => {
                    for (const sel of selectors) {
                        const visible = Array.from(document.querySelectorAll(sel)).filter((el) => {
                            const rect = el.getBoundingClientRect();
                            return el.offsetParent !== null && rect.width > 0 && rect.height > 0;
                        });
                        if (visible.length > targetIdx) {
                            visible[targetIdx].click();
                            return true;
                        }
                    }
                    return false;
                }""",
                [day_selectors, day_idx],
            )
            if not clicked:
                continue

            any_day_clicked = True
            times = page.locator("input[type=checkbox]:not([disabled]):not(:checked)")
            try:
                times.first.wait_for(state="visible", timeout=1200)
            except Exception:
                pass

            if times.count() > 0:
                print(f"Found free time slot on date #{day_idx + 1} at month offset +{month_offset}")
                broadcast_dates_open()
                first_time = times.first
                first_time.check()
                if not first_time.is_checked():
                    first_time.click()
                return

        if month_offset < max_forward_months:
            clicked_next = False
            for ns in next_month_selectors:
                nxt = page.locator(ns)
                if nxt.count() > 0 and nxt.first.is_visible():
                    nxt.first.click()
                    page.wait_for_timeout(120)
                    clicked_next = True
                    break
            if not clicked_next:
                break

    if any_day_clicked:
        raise NoDatesAvailable("Dates were selectable, but no free time slots were available on any of them.")
    raise NoDatesAvailable(
        f"No selectable calendar dates were available across the current + next {max_forward_months} months."
    )


def wait_for_dates_on_page3(page, deadline=None):
    """
    All-active 150ms AJAX calendar poll with generation-guarded background hybrid CAPTCHA pre-solving.
    Every profile stays armed on Page 3 so when a slot drops, submission fires in ~120ms.
    """
    set_telemetry(stage="PAGE_3_POLLING", captcha_armed=False)
    last_page3_notice = 0.0
    pre_solved = {"code": None, "id": None, "source": None, "src": None, "solving": False, "gen": 0}
    pre_lock = threading.Lock()

    def start_presolve():
        try:
            img_el = captcha_image(page)
            src = img_el.get_attribute("src") or ""
            with pre_lock:
                if pre_solved["solving"] or (pre_solved["code"] and pre_solved["src"] == src):
                    return
                pre_solved["solving"] = True
                my_gen = pre_solved["gen"]
            png_bytes = img_el.screenshot()

            def _worker():
                try:
                    code, cid, source = solve_captcha_bytes_hybrid(png_bytes, "page3_presolve", attempt=1)
                    with pre_lock:
                        if pre_solved["gen"] == my_gen and len(code) >= 3:
                            pre_solved["code"] = code
                            pre_solved["id"] = cid
                            pre_solved["source"] = source
                            pre_solved["src"] = src
                            set_telemetry(captcha_armed=True)
                except Exception as exc:
                    print(f"Pre-solve error: {exc}")
                finally:
                    with pre_lock:
                        pre_solved["solving"] = False

            threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            pass

    last_full_reload = time.monotonic()

    while True:
        cycle_t0 = time.monotonic()
        ensure_profile_running()

        if not is_page3_ready(page):
            body_snippet = " ".join(page.inner_text("body").split())[:220]
            print(f"Not on Page 3 (URL={page.url}): '{body_snippet}'")
            set_telemetry(stage="SESSION_EXPIRED", captcha_armed=False)
            raise SessionExpired(
                "Session expired or redirected away from Page 3; returning to monitor to re-authenticate."
            )

        fill_page3_note(page)

        try:
            pick_first_slot(page, max_forward_months=2)
            with pre_lock:
                if pre_solved["code"]:
                    armed = {
                        "code": pre_solved["code"],
                        "id": pre_solved["id"],
                        "source": pre_solved["source"] or "2CAPTCHA",
                    }
                    # Clear consumed pre-solve so it cannot be reused on a later re-entry
                    pre_solved["gen"] += 1
                    pre_solved["code"] = None
                    pre_solved["id"] = None
                    pre_solved["source"] = None
                    pre_solved["src"] = None
                    set_telemetry(stage="PAGE_3_SUBMITTING", captcha_armed=False)
                    return armed
            set_telemetry(stage="PAGE_3_SUBMITTING", captcha_armed=False)
            return None
        except NoDatesAvailable as no_dates:
            if deadline is not None and time.time() >= deadline:
                raise NoDatesAvailable(
                    f"{no_dates} Workflow window ended; the next run will check again."
                ) from no_dates

            start_presolve()

            stamp = time.strftime("%H:%M:%S")
            if time.time() - last_page3_notice > REALERT:
                update_backend_status(
                    "RUNNING",
                    event_type="NO_DATES_YET",
                    message=(
                        f"{no_dates} Polling Page 3 at max speed with pre-solved CAPTCHA armed."
                    ),
                )
                notify(
                    f"Estonia {CITY}: {no_dates} "
                    "Polling Page 3 at max speed with pre-solved CAPTCHA armed."
                )
                last_page3_notice = time.time()

            # Keep-alive every 45s via Uuenda (page.reload() resets the POST wizard back to Page 1)
            if time.monotonic() - last_full_reload >= 45.0:
                print(f"[{stamp}] Keep-alive Page 3 CAPTCHA refresh...")
                with pre_lock:
                    pre_solved["gen"] += 1
                    pre_solved["code"] = None
                    pre_solved["id"] = None
                    pre_solved["source"] = None
                    pre_solved["src"] = None
                set_telemetry(captcha_armed=False)
                refresh_captcha_fast(page)
                last_full_reload = time.monotonic()
            else:
                prev_btn = page.locator(".flatpickr-prev-month:not(.flatpickr-disabled), .ui-datepicker-prev:not(.ui-state-disabled)")
                for _ in range(2):
                    if prev_btn.count() > 0 and prev_btn.first.is_visible():
                        prev_btn.first.click()
                        page.wait_for_timeout(60)
                page.wait_for_timeout(150)

            cycle_ms = int((time.monotonic() - cycle_t0) * 1000)
            set_telemetry(poll_ms=cycle_ms)

def ensure_service_selected(page, service_label):
    """Selects the service only if not already selected, waiting for any XHR update to settle."""
    sel = page.locator("#broneering_toiming")
    if sel.count() == 0:
        return
    try:
        current_text = sel.evaluate("el => el.options[el.selectedIndex]?.text?.trim() || ''")
        if current_text == service_label:
            return
        try:
            with page.expect_response(lambda r: "broneering" in r.url and r.status == 200, timeout=1500):
                sel.select_option(label=service_label, timeout=3000)
        except Exception:
            sel.select_option(label=service_label, timeout=3000)
    except Exception:
        pass            


def autofill_flow(page, service_label, deadline=None):
    ensure_profile_running()
    set_telemetry(stage="PAGE_1_CAPTCHA", captcha_armed=False)
    ensure_service_selected(page, service_label)

    # Only click Uuenda if the CAPTCHA image isn't already rendered
    img_el = captcha_image(page)
    try:
        loaded = img_el.evaluate("img => Boolean(img && img.complete && img.naturalWidth > 0)")
    except Exception:
        loaded = False
    if not loaded:
        refresh_captcha_fast(page)

    # Page 1 -> Hybrid CAPTCHA -> Next -> Verify Page 2 advance (up to 3 tries)
    success = False
    for attempt in range(1, 4):
        ensure_profile_running()
        print(f"Page 1 CAPTCHA attempt {attempt}/3")
        captcha_text, captcha_id, source = solve_captcha_hybrid(
            page,
            f"page1_attempt_{attempt}",
            attempt=attempt,
            settle_ms=150 if attempt == 1 else 100,
        )
        if not captcha_text:
            update_backend_status(
                "RUNNING",
                event_type="CAPTCHA_RETRY",
                message=f"Page 1 CAPTCHA solver retry ({attempt}/3).",
            )
            continue

        click_next(page, "next page", wait_ms=150)

        is_page2 = (
            page.locator("input[type='text'], input[type='email'], input[type='tel'], input:not([type])").count() >= 3
            and page.locator("#broneering_esindus").count() == 0
        )
        if is_page2:
            if captcha_id:
                try:
                    solver.report(captcha_id, True)
                except Exception:
                    pass
            success = True
            break
        else:
            body_snippet = " ".join(page.inner_text("body").split())[:260]
            print(
                f"Page 1 CAPTCHA ({source}) rejected or didn't advance (attempt {attempt}). "
                f"Body='{body_snippet}'"
            )
            if captcha_id:
                try:
                    solver.report(captcha_id, False)
                except Exception:
                    pass
            ensure_service_selected(page, service_label)

    if not success:
        notify("Auto-fill failed: Page 1 CAPTCHA rejected after 3 attempts.")
        update_backend_status(
            "RUNNING",
            event_type="ERROR",
            message="Page 1 CAPTCHA was rejected after 3 attempts.",
        )
        return False

    # Page 2 -> Instant ~15ms JS population -> Immediate Next
    set_telemetry(stage="PAGE_2_FILL", captcha_armed=False)
    fill_page2_instant(page, PROFILE)
    click_next(page, "next page", wait_ms=150)

    # Catch Page 2 validation errors explicitly instead of looping as SessionExpired
    if not is_page3_ready(page):
        body_snippet = " ".join(page.inner_text("body").split())[:300]
        still_on_page2 = (
            page.locator("#broneering_esindus").count() == 0
            and page.locator("input[type='text'], input[type='email'], input[type='tel'], input:not([type])").count() >= 3
        )
        if still_on_page2:
            raise RuntimeError(f"Page 2 form validation failed: {body_snippet}")
        set_telemetry(stage="SESSION_EXPIRED", captcha_armed=False)
        raise SessionExpired(
            f"Redirected away after Page 2 submit (not on Page 3): {body_snippet}"
        )

    # Page 3: All profiles sit pre-armed here -> Instant sub-second submit (Page 3 screenshots preserved)
    presolved_captcha = wait_for_dates_on_page3(page, deadline)
    fill_page3_note(page)

    success_final = False
    final_source = "LOCAL"
    for attempt in range(1, 4):
        print(f"Final CAPTCHA attempt {attempt}/3")
        if attempt == 1 and presolved_captcha and presolved_captcha.get("code"):
            captcha_text = presolved_captcha["code"]
            captcha_id = presolved_captcha["id"]
            source = presolved_captcha.get("source", "LOCAL")
            print(f"[final_attempt_1] Using pre-solved {source} CAPTCHA '{captcha_text}' -> 0ms solver wait!")
            captcha_input(page).fill(captcha_text)
        else:
            captcha_text, captcha_id, source = solve_captcha_hybrid(
                page,
                f"final_attempt_{attempt}",
                attempt=attempt,
                settle_ms=80,
            )
            if not captcha_text:
                continue

        # Fire click FIRST, capture screenshot while POST is in flight, and wait for the real POST response
        book_btn = page.get_by_role("button", name=re.compile("book the appointment", re.I)).first
        try:
            with page.expect_response(
                lambda r: r.request.method == "POST" and "broneering.mfa.ee" in r.url,
                timeout=15000,
            ):
                book_btn.click(no_wait_after=True)
                try:
                    send_photo(
                        page.screenshot(full_page=False),
                        f"Page 3 submitted: date, note & {source} CAPTCHA filled (attempt {attempt}/3)",
                        stage="before_submit",
                    )
                except Exception:
                    pass
        except Exception:
            pass
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(300)

        body_text = page.inner_text("body").lower()
        has_confirmation = any(w in body_text for w in ("booked", "confirmation", "success"))
        page1_visible = (
            page.locator("#broneering_esindus").count() > 0
            and page.locator("#broneering_esindus").first.is_visible()
        )
        slot_taken = any(
            w in body_text
            for w in ("selected choice is invalid", "kohustuslik", "no longer available")
        )

        if has_confirmation:
            if captcha_id:
                try:
                    solver.report(captcha_id, True)
                except Exception:
                    pass
            final_source = source
            success_final = True
            break
        elif page1_visible:
            set_telemetry(stage="SESSION_EXPIRED", captcha_armed=False)

            raise SessionExpired(
                "Session expired during final submission (redirected to Page 1 without confirmation); re-authenticating."
            )
        elif slot_taken:
            update_backend_status(
                "RUNNING",
                event_type="SLOT_TAKEN",
                message="Time slot was taken by another applicant during final submission.",
            )
            remaining_times = page.locator("input[type=checkbox]:not([disabled]):not(:checked)")
            if remaining_times.count() > 0:
                print("Selected time slot was taken; grabbing next available time slot immediately...")
                first_rem = remaining_times.first
                first_rem.check()
                if not first_rem.is_checked():
                    first_rem.click()
                continue
            send_photo(
                page.screenshot(full_page=False),
                "Time slot was taken by another applicant during final submission; resuming search.",
                stage="slot_taken",
            )
            raise NoDatesAvailable(
                "Time slot was taken by another applicant during final submission."
            )
        else:
            if captcha_id:
                try:
                    solver.report(captcha_id, False)
                except Exception:
                    pass
            send_photo(
                page.screenshot(full_page=False),
                f"Final CAPTCHA ({source}) rejected / submission failed (attempt {attempt}/3). Retrying.",
                stage="final_retry",
            )

    if not success_final:
        notify("Auto-fill failed: Final booking CAPTCHA rejected after 3 attempts.")
        update_backend_status(
            "RUNNING",
            event_type="ERROR",
            message="Final booking CAPTCHA was rejected after 3 attempts.",
        )
        return False

    set_telemetry(stage="BOOKED", captcha_armed=False)
    send_photo(
        page.screenshot(full_page=True),
        "CONFIRMED: Final booking confirmation page",
        stage="confirmed",
        blocking=True,
    )
    body = page.inner_text("body")[:600].replace("\n", " ")
    notify(f"Booking submitted automatically via {final_source}! Page says: {body}")
    return True


def load_page(page):
    set_telemetry(stage="PAGE_1_LOADING", captcha_armed=False)
    for attempt in range(3):
        resp = None
        try:
            ensure_profile_running()
            resp = page.goto(URL, wait_until="domcontentloaded", timeout=40000)
            title = (page.title() or "").strip()
            if "request rejected" in title.lower():
                snippet = " ".join(page.inner_text("body").split())[:180]
                raise WafBlocked(f"F5 WAF rejected request (HTTP {resp.status if resp else '?'}): {snippet}")
            page.wait_for_selector("#broneering_esindus", timeout=30000)
            return True
        except (MonitoringStopped, WafBlocked, requests.RequestException):
            raise
        except Exception as e:
            status = resp.status if resp else "no-response"
            try:
                title = page.title()
                snippet = " ".join(page.inner_text("body").split())[:180]
            except Exception:
                title, snippet = "", ""
            print(f"Load attempt {attempt + 1} failed (HTTP {status} | title='{title}'): {e}")
            if snippet and attempt == 0:
                print(f"Page body snippet: '{snippet}'")
            page.wait_for_timeout(2000)
    return False


def main():
    global DATES_OPEN, LAST_PROFILE_CHECK, ROLE, BACKEND_FAIL_COUNT

    # Startup retry loop so Render free-tier cold starts (~50s) or brief DB hiccups don't kill the job
    profile_running = False
    for startup_attempt in range(1, MAX_BACKEND_FAILS + 1):
        try:
            profile_running = load_backend_profile()
            BACKEND_FAIL_COUNT = 0
            break
        except requests.RequestException as exc:
            print(f"Startup backend check failed ({startup_attempt}/{MAX_BACKEND_FAILS}): {exc}")
            if startup_attempt >= MAX_BACKEND_FAILS:
                notify(
                    f"Estonia {CITY} (Profile {PROFILE_ID}): "
                    f"Runner stopped because backend was unreachable on startup: {exc}"
                )
                with open(f"{FLAG_DIR}/stopped.flag", "w", encoding="utf-8") as flag:
                    flag.write("backend unavailable")
                raise
            time.sleep(12)

    if not profile_running:
        print(f"Profile {PROFILE_ID} is not RUNNING; stopping runner.")
        with open(f"{FLAG_DIR}/stopped.flag", "w", encoding="utf-8") as flag:
            flag.write("profile stopped")
        return
    LAST_PROFILE_CHECK = time.monotonic()
    try:
        update_backend_status("RUNNING")
    except MonitoringStopped:
        with open(f"{FLAG_DIR}/stopped.flag", "w", encoding="utf-8") as flag:
            flag.write("profile stopped")
        return

    live_log_stop = threading.Event()
    live_log_thread = threading.Thread(
        target=publish_live_logs,
        args=(live_log_stop,),
        daemon=True,
    )
    live_log_thread.start()

    if TEST_MODE:
        notify("TEST: the bot can post here.")

    stagger = profile_stagger_seconds()
    if stagger > 0 and not TEST_MODE:
        print(f"Staggering startup for profile {PROFILE_ID} by {stagger:.1f}s...")
        time.sleep(stagger)

    start = time.time()
    last_no_dates_notice = 0.0
    last_key, load_fails, waf_fails, booked = None, 0, 0, False

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context, page = create_fast_context(browser)

        while True:
            t0 = time.time()
            try:
                ensure_profile_running()

                if not load_page(page):
                    load_fails += 1
                    print("site did not load, fail count", load_fails)
                    if load_fails == 1:
                        update_backend_status(
                            "RUNNING",
                            event_type="ERROR",
                            message="Appointment site did not load after three attempts.",
                        )
                    if load_fails >= 5:
                        print("5 consecutive load failures (likely IP block/rate-limit); exiting to self-chain on a fresh IP...")
                        update_backend_status(
                            "RUNNING",
                            event_type="ERROR",
                            message="Site blocked or unreachable on this runner IP; rotating to a fresh runner.",
                        )
                        break
                    try:
                        page.close()
                        context.close()
                    except Exception:
                        pass
                    context, page = create_fast_context(browser)
                    backoff = min(30.0, 10.0 * load_fails)
                    print(f"Reset browser context; backing off {backoff:.0f}s before retry...")
                    time.sleep(backoff)
                    continue
                else:
                    load_fails = 0
                    waf_fails = 0
                    services = get_services(page, CITY)
                    stamp = time.strftime("%H:%M:%S")
                    print(f"[{stamp}] {CITY} services:", services)

                    if TEST_MODE:
                        notify(f"TEST: {CITY} services right now: {services or 'none'}")
                    elif services:
                        last_key = tuple(sorted(services))

                        if AUTOFILL:
                            match = next((s for s in services
                                          if SERVICE_MATCH.lower() in s.lower()), None)
                            if match:
                                try:
                                    if autofill_flow(
                                        page,
                                        match,
                                        deadline=start + max(LOOP_SECONDS, 0),
                                    ):
                                        booked = True
                                        with open(f"{FLAG_DIR}/booked.flag", "w", encoding="utf-8") as flag:
                                            flag.write("1")
                                        update_backend_status("BOOKED")
                                    else:
                                        notify("Auto-fill stopped (CAPTCHA failed). Continuing to monitor...")
                                except SessionExpired as se:
                                    print(f"[{time.strftime('%H:%M:%S')}] {se}")
                                    update_backend_status(
                                        "RUNNING",
                                        event_type="SESSION_EXPIRED",
                                        message=str(se),
                                    )
                                except NoDatesAvailable as nda:
                                    print(f"[{time.strftime('%H:%M:%S')}] {nda} Continuing continuous loop...")
                                    if time.time() - last_no_dates_notice > REALERT:
                                        update_backend_status(
                                            "RUNNING",
                                            event_type="NO_DATES_YET",
                                            message=f"{nda} Bot remains RUNNING and checking continuously.",
                                        )
                                        notify(f"Estonia {CITY}: {nda} Continuing continuous monitoring...")
                                        last_no_dates_notice = time.time()
                                except MonitoringStopped:
                                    raise
                                except requests.RequestException:
                                    raise
                                except Exception as e:
                                    set_telemetry(stage="ERROR", captcha_armed=False)
                                    update_backend_status(
                                        "ERROR",
                                        error_message=str(e),
                                        event_type="ERROR",
                                        message=f"Automation error: {e}",
                                    )
                                    LAST_PROFILE_CHECK = 0.0
                                    send_photo(
                                        page.screenshot(full_page=True),
                                        f"Auto-fill error: {e}",
                                        stage="error",
                                    )
                                    notify(f"Auto-fill error: {e}\nBook manually: {URL}")
                    else:
                        last_key = None
            except WafBlocked as wb:
                waf_fails += 1
                print(f"[{time.strftime('%H:%M:%S')}] {wb} (waf_fails={waf_fails})")
                if waf_fails >= 2:
                    print("F5 WAF rejected this runner IP twice; exiting immediately to self-chain on a fresh IP...")
                    update_backend_status(
                        "RUNNING",
                        event_type="ERROR",
                        message="F5 WAF rejected this runner IP; rotating to a fresh runner.",
                    )
                    break
                try:
                    page.close()
                    context.close()
                except Exception:
                    pass
                context, page = create_fast_context(browser)
                continue
            except MonitoringStopped as e:
                print(e)
                with open(f"{FLAG_DIR}/stopped.flag", "w", encoding="utf-8") as flag:
                    flag.write("profile stopped")
                break
            except requests.RequestException as e:
                print(f"Backend API unavailable after {MAX_BACKEND_FAILS} consecutive attempts: {e}")
                notify(
                    f"Estonia {CITY} (Profile {PROFILE_ID}): "
                    f"Stopped after {MAX_BACKEND_FAILS} consecutive backend errors: {e}"
                )
                with open(f"{FLAG_DIR}/stopped.flag", "w", encoding="utf-8") as flag:
                    flag.write("backend unavailable")
                sys.exit(1)
            except Exception as e:
                print("Check error:", e)

            if booked or TEST_MODE or LOOP_SECONDS <= 0:
                break
            if time.time() - start + INTERVAL > LOOP_SECONDS:
                break
            time.sleep(max(0.5, INTERVAL - (time.time() - t0)))

        for t in upload_threads:
            t.join(timeout=15)
        try:
            page.close()
            context.close()
        except Exception:
            pass
        browser.close()

    live_log_stop.set()
    live_log_thread.join(timeout=2)

    if telegram_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()