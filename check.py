"""
Estonian MFA booking monitor - v11.2
System Chrome Fast-Start, Pre-Warmed ONNX (0.45 threshold) + 2Captcha (6-char strict, 25s cap),
Zero-Blocking Hot Path (Background Profile Sync), Multi-Profile Time-Slot Offset,
Fresh Post-Date-Click Page 3 CAPTCHA Solve, Silent F5 XHR WAF Detection, 340m Watchdog.
"""
import hashlib
import io
import os
import re
import shutil
import signal
import sys
import threading
import time
from collections import deque

import requests
from playwright.sync_api import sync_playwright
from twocaptcha import TwoCaptcha

FLAG_DIR = "debug"
OUT = "/dev/shm/estonia_debug" if os.path.isdir("/dev/shm") else "debug"
os.makedirs(FLAG_DIR, exist_ok=True)
os.makedirs(OUT, exist_ok=True)


def _write_flag(name: str, content: str) -> None:
    try:
        with open(os.path.join(FLAG_DIR, name), "w", encoding="utf-8") as flag:
            flag.write(content)
    except OSError as exc:
        print(f"Could not write flag {name}: {exc}")


def _require_env(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if not val:
        print(f"FATAL: Missing required environment variable: {key}")
        _write_flag("stopped.flag", f"missing env {key}")
        sys.exit(1)
    return val


try:
    from local_captcha import LocalCaptchaSolver
except Exception as _imp_exc:
    LocalCaptchaSolver = None
    print(f"[CAPTCHA] local_captcha import skipped ({_imp_exc}); using 2Captcha only.")

TOKEN = _require_env("TG_TOKEN")
CHAT_IDS = [c.strip() for c in _require_env("TG_CHAT_ID").split(",") if c.strip()]
TWOCAPTCHA_API_KEY = _require_env("TWOCAPTCHA_API_KEY")
BACKEND_URL = _require_env("BACKEND_URL").rstrip("/")
API_SECRET = _require_env("API_SECRET")
PROFILE_ID = _require_env("PROFILE_ID")

TEST_MODE = os.environ.get("TEST_MODE") == "1"
AUTOFILL = os.environ.get("AUTOFILL", "1") == "1"
CITY = os.environ.get("CITY", "New Delhi")
SERVICE_MATCH = os.environ.get("SERVICE_MATCH", "Long-stay")
NOTE_TEXT = os.environ.get("NOTE_TEXT", "Long-stay visa (D-visa) application")
LOOP_SECONDS = int(os.environ.get("LOOP_SECONDS", "19800"))
INTERVAL = float(os.environ.get("INTERVAL_SECONDS", "1.5"))
REALERT = int(os.environ.get("REALERT_SECONDS", "900"))
PAGE3_EMPTY_POLL_SECONDS = float(os.environ.get("PAGE3_EMPTY_POLL_SECONDS", "20"))
LOCAL_CONF_THRESHOLD = float(os.environ.get("LOCAL_CONF_THRESHOLD", "0.45"))
FINAL_CONF_THRESHOLD = float(os.environ.get("FINAL_CONF_THRESHOLD", "0.45"))
MAX_BACKEND_FAILS = int(os.environ.get("MAX_BACKEND_FAILS", "5"))
WAF_ROTATIONS = int(os.environ.get("WAF_ROTATIONS", "0") or "0")
MAX_WAF_ROTATIONS = int(os.environ.get("MAX_WAF_ROTATIONS", "4"))
ACTIVE_RUN_ID = os.environ.get("GITHUB_RUN_ID")
URL = "https://broneering.mfa.ee/en/"
DEFAULT_CAPTCHA_CHARS = set("23456789abcdefhjkmnprstuvwxyz")
API = f"https://api.telegram.org/bot{TOKEN}"


def _profile_index(profile_id: str) -> int:
    digits = re.findall(r"\d+", profile_id)
    if digits:
        base = int(digits[-1])
        return base if profile_id[0].isdigit() else base + 1
    return sum((i + 1) * ord(c) for i, c in enumerate(profile_id))


PROFILE_SLOT_OFFSET = _profile_index(PROFILE_ID)

solver = TwoCaptcha(TWOCAPTCHA_API_KEY, pollingInterval=1, defaultTimeout=25)

local_solver = None
if LocalCaptchaSolver is not None:
    try:
        _base_dir = os.path.dirname(os.path.abspath(__file__))
        local_solver = LocalCaptchaSolver(
            model_path=os.path.join(_base_dir, "models", "captcha_model.onnx"),
            charset_path=os.path.join(_base_dir, "models", "charset.json"),
        )
        print(
            f"[CAPTCHA] Local ONNX solver loaded & warmed "
            f"(page1>={LOCAL_CONF_THRESHOLD:.2f}, final>={FINAL_CONF_THRESHOLD:.2f})."
        )
    except Exception as _onnx_exc:
        local_solver = None
        print(f"[CAPTCHA] Local ONNX solver unavailable ({_onnx_exc}); using 2Captcha only.")

PROFILE = {}
PROFILE_LOCK = threading.Lock()
LIVE_LOG_BUFFER = deque(maxlen=40)
LIVE_LOG_LOCK = threading.Lock()
STATUS_UPDATE_LOCK = threading.Lock()
STOP_EVENT = threading.Event()
CURRENT_STAGE = "STARTING"
CAPTCHA_ARMED = False
LAST_POLL_MS = None
upload_threads = []


def set_telemetry(stage=None, captcha_armed=None, poll_ms=None):
    global CURRENT_STAGE, CAPTCHA_ARMED, LAST_POLL_MS
    if stage is not None:
        CURRENT_STAGE = str(stage)[:60]
    if captcha_armed is not None:
        CAPTCHA_ARMED = bool(captcha_armed)
    if poll_ms is not None:
        LAST_POLL_MS = max(0, min(int(poll_ms), 60000))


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
        pending = getattr(sys.stdout, "pending", "")
        if pending:
            lines.append(pending)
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
    return float((PROFILE_SLOT_OFFSET % 5) * 0.4)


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

    global CITY, SERVICE_MATCH, NOTE_TEXT
    with PROFILE_LOCK:
        CITY = (profile.get("city") or CITY).strip()
        SERVICE_MATCH = (profile.get("service_match") or SERVICE_MATCH).strip()
        NOTE_TEXT = (profile.get("note_text") or NOTE_TEXT).strip()
        PROFILE["first name"] = (profile.get("first_name") or "").strip()
        PROFILE["surname"] = (profile.get("surname") or "").strip()
        PROFILE["date of birth"] = (profile.get("dob") or "").strip()
        PROFILE["phone"] = re.sub(r"[\s()-]+", "", (profile.get("phone") or "").strip())
        PROFILE["e-mail"] = (profile.get("email") or "").strip()
        PROFILE["visa application number"] = (profile.get("visa_app_no") or "").strip()
    return True


def ensure_profile_running():
    """0ms hot-path check; stop detection and 60s profile sync run exclusively on the background thread."""
    if STOP_EVENT.is_set():
        raise MonitoringStopped(f"Profile {PROFILE_ID} stop signal received.")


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
        "current_stage": CURRENT_STAGE[:60],
        "captcha_armed": CAPTCHA_ARMED,
        "poll_ms": LAST_POLL_MS,
        "error_message": error_message,
        "event_type": event_type,
        "message": message[:500] if message else None,
    }
    with STATUS_UPDATE_LOCK:
        try:
            response = requests.post(
                f"{BACKEND_URL}/api/profile/status",
                headers=backend_headers(),
                json=body,
                timeout=15,
            )
            response.raise_for_status()
        except requests.HTTPError as exc:
            if status == "RUNNING" and exc.response is not None and exc.response.status_code == 409:
                STOP_EVENT.set()
                raise MonitoringStopped(f"Profile {PROFILE_ID} is no longer RUNNING.") from exc
            print(f"Could not update backend status to {status}: {exc}")
        except requests.RequestException as exc:
            print(f"Could not update backend status to {status}: {exc}")


def update_backend_status_async(status, error_message=None, event_type=None, message=None):
    def _worker():
        try:
            update_backend_status(status, error_message=error_message, event_type=event_type, message=message)
        except MonitoringStopped:
            STOP_EVENT.set()

    upload_threads[:] = [th for th in upload_threads if th.is_alive()]
    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    upload_threads.append(t)


def backend_sync_loop(stop_event):
    """Pushes live logs every 8s (detecting dashboard Stop via HTTP 409) and syncs profile edits every 60s."""
    last_profile_sync = time.monotonic()
    while not stop_event.wait(8):
        if STOP_EVENT.is_set():
            return
        try:
            update_backend_status("RUNNING")
        except MonitoringStopped:
            STOP_EVENT.set()
            return

        if time.monotonic() - last_profile_sync >= 60.0:
            try:
                if not load_backend_profile():
                    STOP_EVENT.set()
                    return
                last_profile_sync = time.monotonic()
            except requests.RequestException as exc:
                print(f"Background profile sync failed (retrying in 30s): {exc}")
                last_profile_sync = time.monotonic() - 30.0


def notify(msg, blocking=False):
    def _send():
        for cid in CHAT_IDS:
            try:
                r = requests.post(f"{API}/sendMessage", data={"chat_id": cid, "text": msg[:4000]}, timeout=20)
                if r.status_code != 200:
                    print("Telegram REJECTED:", r.text[:200])
            except Exception as e:
                print("Telegram error:", e)

    if blocking:
        _send()
        return
    upload_threads[:] = [th for th in upload_threads if th.is_alive()]
    t = threading.Thread(target=_send, daemon=True)
    t.start()
    upload_threads.append(t)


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


def launch_browser(p):
    launch_args = ["--disable-blink-features=AutomationControlled"]
    if os.environ.get("USE_SYSTEM_CHROME", "1") == "1" and shutil.which("google-chrome"):
        try:
            browser = p.chromium.launch(channel="chrome", headless=True, args=launch_args)
            print(f"[BROWSER] Launched system google-chrome ({browser.version}).")
            return browser
        except Exception as exc:
            print(f"[BROWSER] System chrome failed ({exc}); falling back to Playwright Chromium.")
    browser = p.chromium.launch(headless=True, args=launch_args)
    print(f"[BROWSER] Launched Playwright Chromium ({browser.version}).")
    return browser


def create_fast_context(browser):
    major_ver = browser.version.split(".")[0] if getattr(browser, "version", "") else "131"
    context = browser.new_context(
        viewport={"width": 1366, "height": 900},
        locale="en-US",
        user_agent=(
            f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major_ver}.0.0.0 Safari/537.36"
        ),
        extra_http_headers={
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
    )
    context.set_default_timeout(15000)
    page = context.new_page()

    # Abort only heavy fonts/media by extension instead of intercepting every HTML/XHR request
    page.route(
        re.compile(r"\.(?:woff2?|ttf|otf|eot|mp4|webm|mp3|ogg)(?:\?.*)?$", re.I),
        lambda route: route.abort(),
    )
    return context, page


def check_waf_page(page, resp=None):
    try:
        title = (page.title() or "").strip().lower()
    except Exception:
        title = ""
    if "request rejected" in title:
        try:
            snippet = " ".join(page.inner_text("body").split())[:180]
        except Exception:
            snippet = title
        status = resp.status if resp else "?"
        raise WafBlocked(f"F5 WAF rejected request (HTTP {status}): {snippet}")


def check_waf_response(resp, context_label="XHR"):
    if resp is None:
        return
    try:
        ctype = (resp.headers.get("content-type") or "").lower()
        if "html" in ctype or "text" in ctype or "json" in ctype or not ctype:
            body = resp.text()
            if "request rejected" in body.lower() and "support id" in body.lower():
                snippet = " ".join(re.sub(r"<[^>]+>", " ", body).split())[:180]
                raise WafBlocked(f"F5 WAF rejected {context_label} (HTTP {resp.status}): {snippet}")
    except WafBlocked:
        raise
    except Exception:
        pass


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
        with page.expect_response(
            lambda r: r.request.resource_type in ("xhr", "fetch") and r.status == 200,
            timeout=4000,
        ) as resp_info:
            sel.select_option(label=label)
        check_waf_response(resp_info.value, "Page 1 services XHR")
        page.wait_for_timeout(30)
    except WafBlocked:
        raise
    except Exception:
        for _ in range(10):
            opts = [o.strip() for o in page.locator("#broneering_toiming option").all_inner_texts()]
            if [o for o in opts if o]:
                break
            page.wait_for_timeout(120)

    opts = [o.strip() for o in page.locator("#broneering_toiming option").all_inner_texts()]
    services = [o for o in opts if o]
    if not services:
        check_waf_page(page)
    return services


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
            with page.expect_response(
                lambda r: r.request.resource_type in ("xhr", "fetch") and r.status == 200,
                timeout=1500,
            ) as resp_info:
                sel.select_option(label=service_label, timeout=3000)
            check_waf_response(resp_info.value, "Page 1 service select XHR")
        except WafBlocked:
            raise
        except Exception:
            after_text = sel.evaluate("el => el.options[el.selectedIndex]?.text?.trim() || ''")
            if after_text != service_label:
                sel.select_option(label=service_label, timeout=3000)
    except WafBlocked:
        raise
    except Exception:
        pass


def fill_page2_instant(page, profile_dict):
    """Populates all 6 Page 2 fields in one ~15ms JS evaluation (label-matched with DOM-order fallback)."""
    ordered_fields = [
        ("first name", str(profile_dict["first name"])),
        ("surname", str(profile_dict["surname"])),
        ("date of birth", str(profile_dict["date of birth"])),
        ("phone", str(profile_dict["phone"])),
        ("e-mail", str(profile_dict["e-mail"])),
        ("application number", str(profile_dict["visa application number"])),
    ]
    if any(not v for _, v in ordered_fields):
        raise RuntimeError("Missing required profile field value for Page 2.")

    filled_count = page.evaluate(
        """(fields) => {
            const visibleInputs = Array.from(
                document.querySelectorAll("input[type='text'], input[type='email'], input[type='tel'], input:not([type])")
            ).filter(el => el.offsetParent !== null && !el.disabled && !el.readOnly);

            const used = new Set();
            const findByLabel = (needle) => {
                const labels = Array.from(document.querySelectorAll("label"));
                for (const lbl of labels) {
                    if ((lbl.innerText || "").toLowerCase().includes(needle)) {
                        const forId = lbl.getAttribute("for");
                        let el = forId ? document.getElementById(forId) : null;
                        if (!el) el = lbl.querySelector("input");
                        if (!el && lbl.nextElementSibling) {
                            el = lbl.nextElementSibling.matches("input")
                                ? lbl.nextElementSibling
                                : lbl.nextElementSibling.querySelector("input");
                        }
                        if (el && visibleInputs.includes(el) && !used.has(el)) return el;
                    }
                }
                return null;
            };

            let count = 0;
            fields.forEach(([needle, val], idx) => {
                let el = findByLabel(needle);
                if (!el && visibleInputs[idx] && !used.has(visibleInputs[idx])) {
                    el = visibleInputs[idx];
                }
                if (!el) return;
                used.add(el);
                el.focus();
                el.value = val;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.blur();
                count += 1;
            });
            return count;
        }""",
        ordered_fields,
    )
    if filled_count < len(ordered_fields):
        raise RuntimeError(f"Expected 6 Page 2 inputs, filled {filled_count}.")


def captcha_input(page):
    loc = page.get_by_label(re.compile("following code", re.I))
    if loc.count() == 0:
        loc = page.locator("input[name*='captcha' i], input[id*='captcha' i]")
    if loc.count() == 0:
        loc = page.locator(".captcha-row input, tr:has(img[src*='captcha']) input, table input[type='text']").last
    return loc.first


def captcha_image(page):
    for selector in (
        "form img[src*='captcha' i], form img[id*='captcha' i], form img[alt*='captcha' i]",
        "img[src*='captcha' i], img[id*='captcha' i], img[alt*='captcha' i]",
        "form img[src^='data:image']",
    ):
        loc = page.locator(selector)
        if loc.count() > 0:
            return loc.first
    return captcha_input(page).locator("xpath=preceding::img[1]").first


def _captcha_src(page) -> str:
    try:
        return captcha_image(page).get_attribute("src", timeout=500) or ""
    except Exception:
        return ""


def _captcha_src_sig(src: str) -> str:
    if not src:
        return "empty"
    return f"len={len(src)}:{hashlib.sha1(src.encode('utf-8', 'ignore')).hexdigest()[:8]}"


def _is_blank_png(png_bytes: bytes) -> bool:
    """<0.5ms check to catch solid-white/solid-black unrendered CAPTCHA screenshots before hitting 2Captcha."""
    try:
        import numpy as np
        from PIL import Image

        arr = np.asarray(Image.open(io.BytesIO(png_bytes)).convert("L"), dtype=np.float32)
        return float(arr.std()) < 6.0
    except Exception:
        return False


def wait_captcha_ready(page, timeout=1500) -> bool:
    """Returns immediately (0ms) if the CAPTCHA image is painted with valid CAPTCHA dimensions."""
    try:
        img_el = captcha_image(page)
        handle = img_el.element_handle(timeout=timeout)
        if handle is None:
            return False
        page.wait_for_function(
            "img => Boolean(img && img.complete && img.naturalWidth >= 80 && img.naturalHeight >= 20 && img.naturalWidth > img.naturalHeight)",
            arg=handle,
            timeout=timeout,
        )
        return True
    except Exception:
        return False


def refresh_captcha_fast(page):
    """Clicks 'Uuenda' and waits for the refreshed image HTTP response."""
    refresh_btn = page.get_by_role("button", name=re.compile("Uuenda|refresh|reload", re.I))
    if refresh_btn.count() == 0:
        return
    try:
        with page.expect_response(
            lambda r: (
                r.status == 200
                and (
                    r.request.resource_type == "image"
                    or "captcha" in r.url.lower()
                    or r.headers.get("content-type", "").startswith("image/")
                )
            ),
            timeout=3000,
        ):
            refresh_btn.first.click()
    except Exception:
        page.wait_for_timeout(200)
    wait_captcha_ready(page, timeout=1500)


def solve_captcha_bytes_with_2captcha(png_bytes: bytes, stage: str):
    captcha_path = f"{OUT}/captcha_{PROFILE_ID}_{stage}_{int(time.time() * 1000)}.png"
    with open(captcha_path, "wb") as f:
        f.write(png_bytes)
    try:
        result = solver.normal(captcha_path, caseSensitive=0, minLen=6, maxLen=6)
        code = (result.get("code") or "").strip().lower()
        cid = result.get("captchaId")
        print(f"[{stage}] 2Captcha solved text: '{code}' (ID: {cid})")
        return code, cid
    finally:
        try:
            os.remove(captcha_path)
        except OSError:
            pass


def solve_captcha_bytes_hybrid(
    png_bytes: bytes,
    stage: str,
    attempt: int = 1,
    conf_threshold: float = LOCAL_CONF_THRESHOLD,
):
    if local_solver is not None and attempt <= 2:
        try:
            pred, conf, ms = local_solver.solve(png_bytes)
            if len(pred) == 6 and conf >= conf_threshold:
                print(f"[{stage}] LOCAL solved '{pred}' (conf={conf:.2f}, {ms:.1f}ms)")
                return pred, None, "LOCAL"
            print(
                f"[{stage}] LOCAL low confidence '{pred}' (conf={conf:.2f}, {ms:.1f}ms, req>={conf_threshold:.2f}) "
                "-> falling back to 2Captcha"
            )
        except Exception as exc:
            print(f"[{stage}] LOCAL solver error ({exc}) -> falling back to 2Captcha")

    code, cid = solve_captcha_bytes_with_2captcha(png_bytes, stage)
    return code, cid, "2CAPTCHA"


def solve_captcha_hybrid(
    page,
    stage,
    attempt=1,
    settle_ms=0,
    conf_threshold=LOCAL_CONF_THRESHOLD,
):
    try:
        if settle_ms > 0:
            page.wait_for_timeout(settle_ms)

        # Re-capture up to 3x locally if mid-paint/blank; never upload a blank image to 2Captcha
        for capture_try in range(3):
            if not wait_captcha_ready(page, timeout=2000):
                refresh_captcha_fast(page)
            png_bytes = captcha_image(page).screenshot()
            if not _is_blank_png(png_bytes):
                if local_solver is not None and attempt <= 2:
                    pred, conf, ms = local_solver.solve(png_bytes)
                    if len(pred) == 6 and conf >= conf_threshold:
                        print(f"[{stage}] LOCAL solved '{pred}' (conf={conf:.2f}, {ms:.1f}ms)")
                        captcha_input(page).fill(pred)
                        return pred, None, "LOCAL"
                    if len(pred) == 0 and conf < 0.05 and capture_try < 2:
                        print(f"[{stage}] Blank/unreadable capture #{capture_try + 1} (conf=0.00); retrying screenshot...")
                        page.wait_for_timeout(150)
                        continue
                    print(
                        f"[{stage}] LOCAL low confidence '{pred}' (conf={conf:.2f}, {ms:.1f}ms, req>={conf_threshold:.2f}) "
                        "-> falling back to 2Captcha"
                    )
                    code, cid = solve_captcha_bytes_with_2captcha(png_bytes, stage)
                    source = "2CAPTCHA"
                else:
                    code, cid = solve_captcha_bytes_with_2captcha(png_bytes, stage)
                    source = "2CAPTCHA"

                if len(code) != 6:
                    print(f"[{stage}] Discarding invalid {source} CAPTCHA length ({len(code)}): '{code}'")
                    if cid:
                        try:
                            solver.report(cid, False)
                        except Exception:
                            pass
                    refresh_captcha_fast(page)
                    return None, None, "NONE"

                valid_chars = set(local_solver.chars) if local_solver is not None else DEFAULT_CAPTCHA_CHARS
                bad_chars = sorted(set(code) - valid_chars)
                if bad_chars:
                    if attempt < 3:
                        # Soft-guard: refresh once so ONNX can try a fresh image instead of submitting likely misread chars
                        print(
                            f"[{stage}] {source} returned out-of-charset char(s) {bad_chars} in '{code}'; "
                            "refreshing once (will accept on attempt 3 if portal changed alphabet)."
                        )
                        refresh_captcha_fast(page)
                        return None, None, "NONE"
                    print(
                        f"[{stage}] [CAPTCHA_ALERT] {source} returned out-of-charset char(s) {bad_chars} in '{code}' "
                        "on final attempt 3; submitting anyway. If this passes, update charset.json and retrain ONNX."
                    )

                captcha_input(page).fill(code)
                return code, cid, source

            print(f"[{stage}] Blank CAPTCHA screenshot #{capture_try + 1}; waiting 150ms...")
            if capture_try == 1:
                refresh_captcha_fast(page)
            else:
                page.wait_for_timeout(150)
    except Exception as e:
        print(f"CAPTCHA solver error on {stage}: {e}")
    return None, None, "NONE"


def click_next(page, name_pat="next page|book the appointment", wait_ms=0):
    btn = page.get_by_role("button", name=re.compile(name_pat, re.I)).first
    try:
        with page.expect_navigation(wait_until="domcontentloaded", timeout=15000):
            btn.click()
    except Exception:
        page.wait_for_load_state("domcontentloaded")
    check_waf_page(page)
    if wait_ms > 0:
        page.wait_for_timeout(wait_ms)


def is_page3_ready(page):
    if page.locator("#broneering_esindus").count() > 0 and page.locator("#broneering_esindus").first.is_visible():
        return False
    book_btn = page.get_by_role("button", name=re.compile("book the appointment", re.I))
    return book_btn.count() > 0 and book_btn.first.is_visible()


def fill_page3_note(page):
    """Single ~3ms JS fill for Page 3 note textarea."""
    with PROFILE_LOCK:
        note_text = NOTE_TEXT[:250]
    try:
        page.evaluate(
            """(txt) => {
                const ta = document.querySelector("textarea");
                if (ta && !ta.value.trim()) {
                    ta.value = txt;
                    ta.dispatchEvent(new Event('input', { bubbles: true }));
                    ta.dispatchEvent(new Event('change', { bubbles: true }));
                }
            }""",
            note_text,
        )
    except Exception:
        pass


def ensure_time_slot_checked(page, use_offset=True):
    """
    Fast 1-call JS visibility check for time slots.
    When >1 free time slot is visible, spreads 4-5 concurrent profiles across slots using PROFILE_SLOT_OFFSET.
    """
    slot_counts = page.evaluate(
        """() => {
            const boxes = Array.from(document.querySelectorAll("input[type='checkbox']")).filter((el) => {
                const rect = el.getBoundingClientRect();
                return !el.disabled && el.offsetParent !== null && rect.width > 0 && rect.height > 0;
            });
            let checked = 0, unchecked = 0;
            for (const el of boxes) {
                if (el.checked) checked++;
                else unchecked++;
            }
            return { checked, unchecked };
        }"""
    )
    if slot_counts["checked"] > 0:
        return True
    if slot_counts["unchecked"] == 0:
        return False

    unchecked = page.locator("input[type=checkbox]:not([disabled]):not(:checked):visible")
    live_count = unchecked.count()
    if live_count == 0:
        return page.locator("input[type=checkbox]:not([disabled]):checked:visible").count() > 0

    target_idx = (PROFILE_SLOT_OFFSET % live_count) if (use_offset and live_count > 1) else 0
    for candidate in (unchecked.nth(target_idx), unchecked.first):
        try:
            candidate.check(timeout=2000)
            if page.locator("input[type=checkbox]:not([disabled]):checked:visible").count() > 0:
                return True
        except Exception:
            try:
                candidate.click(timeout=2000)
                if page.locator("input[type=checkbox]:not([disabled]):checked:visible").count() > 0:
                    return True
            except Exception:
                continue
    return False


def pick_first_slot(page, max_forward_months=2, use_offset=True):
    """
    Scans every visible selectable date across current + next `max_forward_months` months.
    Uses XHR-aware waiting on day click (with silent F5 WAF check) and 1-call JS slot detection.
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
            def _click_day():
                return page.evaluate(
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

            src_before_day = _captcha_src(page)
            clicked = False
            xhr_ok = False
            try:
                with page.expect_response(
                    lambda r: r.request.resource_type in ("xhr", "fetch") and r.status == 200,
                    timeout=2000,
                ) as resp_info:
                    clicked = _click_day()
                xhr_ok = True
                check_waf_response(resp_info.value, "Page 3 date-slot XHR")
                page.wait_for_timeout(25)
            except WafBlocked:
                raise
            except Exception:
                if not clicked:
                    clicked = _click_day()
                page.wait_for_timeout(100)

            if not clicked:
                continue

            any_day_clicked = True
            slot_found = ensure_time_slot_checked(page, use_offset=use_offset)
            if not slot_found and not xhr_ok:
                try:
                    page.locator("input[type=checkbox]:not([disabled]):visible").first.wait_for(
                        state="visible",
                        timeout=200,
                    )
                    slot_found = ensure_time_slot_checked(page, use_offset=use_offset)
                except Exception:
                    pass

            if slot_found:
                print(f"Found free time slot on date #{day_idx + 1} at month offset +{month_offset}")
                if src_before_day:
                    try:
                        page.wait_for_function(
                            """(prev) => {
                                const img = document.querySelector(
                                    "form img[src*='captcha' i], img[src*='captcha' i], form img[src^='data:image']"
                                );
                                if (!img) return false;
                                const cur = img.getAttribute('src') || '';
                                return cur !== prev && img.complete && img.naturalWidth >= 80 && img.naturalHeight >= 20;
                            }""",
                            arg=src_before_day,
                            timeout=1200,
                        )
                    except Exception:
                        pass
                sig_before = _captcha_src_sig(src_before_day)
                sig_after = _captcha_src_sig(_captcha_src(page))
                if sig_before != sig_after:
                    print(f"[PAGE3_CAPTCHA] Swapped after winning date click ({sig_before} -> {sig_after})")
                else:
                    print(f"[PAGE3_CAPTCHA] Unchanged after winning date click ({sig_after})")
                return

        if month_offset < max_forward_months:
            clicked_next = False
            for ns in next_month_selectors:
                nxt = page.locator(ns)
                if nxt.count() > 0 and nxt.first.is_visible():
                    nxt.first.click()
                    page.wait_for_timeout(60)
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
    Checks Page 3 immediately at full speed.
    - If a free time slot exists on Pass 1, returns immediately with 0ms polling overhead.
    - If NO dates are clickable (static HTML calendar), exits immediately to refresh via Page 1.
    - If dates are clickable with 0 free slots, polls at 1.0s for up to PAGE3_EMPTY_POLL_SECONDS
      to catch cancellations without triggering F5 WAF, then exits to refresh the calendar.
    """
    set_telemetry(stage="PAGE_3_POLLING", captcha_armed=False)
    entered_at = time.monotonic()
    logged_empty = False

    while True:
        cycle_t0 = time.monotonic()
        ensure_profile_running()
        check_waf_page(page)

        if not is_page3_ready(page):
            body_snippet = " ".join(page.inner_text("body").split())[:220]
            print(f"Not on Page 3 (URL={page.url}): '{body_snippet}'")
            set_telemetry(stage="SESSION_EXPIRED", captcha_armed=False)
            raise SessionExpired(
                "Session expired or redirected away from Page 3; returning to monitor to re-authenticate."
            )

        fill_page3_note(page)

        try:
            pick_first_slot(page, max_forward_months=2, use_offset=True)
            set_telemetry(stage="PAGE_3_SUBMITTING", captcha_armed=False)
            return
        except NoDatesAvailable as no_dates:
            msg = str(no_dates)
            if not logged_empty:
                print(f"[{time.strftime('%H:%M:%S')}] Page 3: {msg}")
                logged_empty = True

            if "No selectable calendar dates" in msg:
                raise

            if deadline is not None and time.time() >= deadline:
                raise NoDatesAvailable(
                    f"{msg} Workflow window ended; the next run will check again."
                ) from no_dates

            if time.monotonic() - entered_at >= PAGE3_EMPTY_POLL_SECONDS:
                raise NoDatesAvailable(
                    f"{msg} Refreshing calendar via Page 1 after {PAGE3_EMPTY_POLL_SECONDS:.0f}s."
                ) from no_dates

            prev_btn = page.locator(
                ".flatpickr-prev-month:not(.flatpickr-disabled), "
                ".ui-datepicker-prev:not(.ui-state-disabled)"
            )
            for _ in range(2):
                if prev_btn.count() > 0 and prev_btn.first.is_visible():
                    prev_btn.first.click()
                    page.wait_for_timeout(30)
            page.wait_for_timeout(1000)

            cycle_ms = int((time.monotonic() - cycle_t0) * 1000)
            set_telemetry(poll_ms=cycle_ms)


def is_booking_confirmed(body_text: str) -> bool:
    """Strict confirmation check based on actual Estonian MFA confirmation page markers."""
    return any(
        marker in body_text
        for marker in ("booked time", "broneeritud aeg", "add new booking", "lisa uus broneering")
    )


def autofill_flow(page, service_label, deadline=None):
    ensure_profile_running()
    set_telemetry(stage="PAGE_1_CAPTCHA", captcha_armed=False)
    ensure_service_selected(page, service_label)

    # Wait up to 1s for CAPTCHA image to paint (0ms if already loaded); only click Uuenda if missing
    if not wait_captcha_ready(page, timeout=1000):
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
            settle_ms=0 if attempt == 1 else 40,
            conf_threshold=LOCAL_CONF_THRESHOLD,
        )
        if not captcha_text:
            update_backend_status_async(
                "RUNNING",
                event_type="CAPTCHA_RETRY",
                message=f"Page 1 CAPTCHA solver retry ({attempt}/3).",
            )
            continue

        click_next(page, "next page", wait_ms=0)

        is_page2 = (
            page.locator("#broneering_esindus").count() == 0
            and page.locator("input[type='text'], input[type='email'], input[type='tel'], input:not([type])").count() >= 3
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
        update_backend_status_async(
            "RUNNING",
            event_type="ERROR",
            message="Page 1 CAPTCHA was rejected after 3 attempts.",
        )
        return False

    # Page 2 -> Instant ~15ms label-matched JS population -> Immediate Next
    set_telemetry(stage="PAGE_2_FILL", captcha_armed=False)
    with PROFILE_LOCK:
        profile_snap = dict(PROFILE)
    fill_page2_instant(page, profile_snap)
    click_next(page, "next page", wait_ms=0)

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

    # Page 3: Pick free slot (also waits for winning date's CAPTCHA swap) -> solve via warmed ONNX -> Submit
    wait_for_dates_on_page3(page, deadline)
    fill_page3_note(page)

    success_final = False
    final_source = "LOCAL"
    for attempt in range(1, 4):
        ensure_profile_running()
        print(f"Final CAPTCHA attempt {attempt}/3")
        if attempt > 1:
            # Guard in case a late navigation from the previous attempt already landed on confirmation
            if is_booking_confirmed(page.inner_text("body").lower()):
                success_final = True
                break
            fill_page3_note(page)
            if not ensure_time_slot_checked(page, use_offset=False):
                pick_first_slot(page, max_forward_months=2, use_offset=False)

        captcha_text, captcha_id, source = solve_captcha_hybrid(
            page,
            f"final_attempt_{attempt}",
            attempt=attempt,
            settle_ms=0 if attempt == 1 else 40,
            conf_threshold=FINAL_CONF_THRESHOLD,
        )
        if not captcha_text:
            continue

        # Fire click FIRST, capture in-flight screenshot with a tight cap, and wait for the NEW document to commit
        book_btn = page.get_by_role("button", name=re.compile("book the appointment", re.I)).first
        post_resp = None
        try:
            with page.expect_navigation(wait_until="domcontentloaded", timeout=15000) as nav_info:
                book_btn.click(no_wait_after=True)
                try:
                    send_photo(
                        page.screenshot(full_page=False, timeout=1500),
                        f"Page 3 submitted: date, note & {source} CAPTCHA filled (attempt {attempt}/3)",
                        stage="before_submit",
                    )
                except Exception:
                    pass
            post_resp = nav_info.value
        except Exception:
            page.wait_for_load_state("domcontentloaded")

        check_waf_page(page, post_resp)
        page.wait_for_timeout(50)

        body_raw = page.inner_text("body")
        body_text = body_raw.lower()
        has_confirmation = is_booking_confirmed(body_text)
        page1_visible = (
            page.locator("#broneering_esindus").count() > 0
            and page.locator("#broneering_esindus").first.is_visible()
        )
        slot_taken = any(
            w in body_text
            for w in ("selected choice is invalid", "no longer available", "already booked", "pole enam saadaval")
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
            update_backend_status_async(
                "RUNNING",
                event_type="SLOT_TAKEN",
                message="Time slot was taken by another applicant during final submission.",
            )
            remaining_times = page.locator("input[type=checkbox]:not([disabled]):not(:checked):visible")
            if remaining_times.count() > 0:
                print("Selected time slot was taken; grabbing next available time slot immediately...")
                try:
                    remaining_times.first.check(timeout=2000)
                    continue
                except Exception:
                    try:
                        remaining_times.first.click(timeout=2000)
                        continue
                    except Exception:
                        pass
            try:
                send_photo(
                    page.screenshot(full_page=False),
                    "Time slot was taken by another applicant during final submission; resuming search.",
                    stage="slot_taken",
                )
            except Exception:
                pass
            raise NoDatesAvailable(
                "Time slot was taken by another applicant during final submission."
            )
        else:
            tail = " ".join(body_raw.split())[-350:]
            print(f"Final submit ({source}) did not confirm (attempt {attempt}/3). Tail='{tail}'")
            if captcha_id:
                try:
                    solver.report(captcha_id, False)
                except Exception:
                    pass
            try:
                send_photo(
                    page.screenshot(full_page=True),
                    f"Final CAPTCHA ({source}) rejected / submission failed (attempt {attempt}/3). Retrying.",
                    stage="final_retry",
                )
            except Exception:
                pass

    if not success_final:
        notify("Auto-fill failed: Final booking CAPTCHA rejected after 3 attempts.")
        update_backend_status_async(
            "RUNNING",
            event_type="ERROR",
            message="Final booking CAPTCHA was rejected after 3 attempts.",
        )
        return False

    set_telemetry(stage="BOOKED", captcha_armed=False)
    print(f"[{time.strftime('%H:%M:%S')}] BOOKED automatically via {final_source}!")
    send_photo(
        page.screenshot(full_page=True),
        "CONFIRMED: Final booking confirmation page",
        stage="confirmed",
        blocking=True,
    )
    body = page.inner_text("body")[:600].replace("\n", " ")
    notify(f"Booking submitted automatically via {final_source}! Page says: {body}", blocking=True)
    return True


def load_page(page):
    set_telemetry(stage="PAGE_1_LOADING", captcha_armed=False)
    for attempt in range(3):
        resp = None
        try:
            ensure_profile_running()
            resp = page.goto(URL, wait_until="domcontentloaded", timeout=40000)
            check_waf_page(page, resp)
            page.wait_for_selector("#broneering_esindus", timeout=8000)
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
            # If the portal loaded but served a non-Page-1 wizard/summary screen, clear session cookies to reset
            if status == 200 and "booking for an appointment" in title.lower():
                try:
                    page.context.clear_cookies()
                    print("Cleared stale portal session cookies before retry.")
                except Exception:
                    pass
            page.wait_for_timeout(1000)
    return False


def _start_watchdog(max_seconds: float):
    def _watch():
        time.sleep(max_seconds)
        print(f"[{time.strftime('%H:%M:%S')}] Hard watchdog reached {max_seconds:.0f}s; exiting for clean self-chain.")
        os._exit(1)

    threading.Thread(target=_watch, daemon=True).start()


def main():
    # Startup retry loop so Render free-tier cold starts (~50s) don't kill the job
    profile_running = False
    for startup_attempt in range(1, MAX_BACKEND_FAILS + 1):
        try:
            profile_running = load_backend_profile()
            break
        except requests.RequestException as exc:
            print(f"Startup backend check failed ({startup_attempt}/{MAX_BACKEND_FAILS}): {exc}")
            if startup_attempt >= MAX_BACKEND_FAILS:
                notify(
                    f"Estonia {CITY} (Profile {PROFILE_ID}): "
                    f"Runner stopped because backend was unreachable on startup: {exc}",
                    blocking=True,
                )
                _write_flag("stopped.flag", "backend unavailable")
                raise
            time.sleep(12)

    if not profile_running:
        print(f"Profile {PROFILE_ID} is not RUNNING; stopping runner.")
        _write_flag("stopped.flag", "profile stopped")
        return

    try:
        update_backend_status("RUNNING")
    except MonitoringStopped:
        _write_flag("stopped.flag", "profile stopped")
        return

    # Prevent GitHub Actions 355m cancellation from silently breaking self-chain
    if LOOP_SECONDS > 0 and not TEST_MODE:
        _start_watchdog(LOOP_SECONDS + 600)

    sync_stop = threading.Event()
    sync_thread = threading.Thread(
        target=backend_sync_loop,
        args=(sync_stop,),
        daemon=True,
    )
    sync_thread.start()

    if TEST_MODE:
        notify("TEST: the bot can post here.", blocking=True)

    stagger = profile_stagger_seconds()
    if stagger > 0 and not TEST_MODE:
        print(f"Staggering startup for profile {PROFILE_ID} by {stagger:.1f}s (slot offset={PROFILE_SLOT_OFFSET})...")
        time.sleep(stagger)

    start = time.time()
    run_started_at = time.monotonic()
    last_no_dates_notice = 0.0
    load_fails, waf_fails, booked, interrupted = 0, 0, False, False

    def _handle_term(signum, _frame):
        elapsed = int(time.monotonic() - run_started_at)
        print(
            f"[{time.strftime('%H:%M:%S')}] Received signal {signum} after {elapsed}s uptime "
            "(GitHub Actions cancellation, timeout, or dashboard stop)."
        )
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, _handle_term)

    with sync_playwright() as p:
        browser = launch_browser(p)
        context, page = create_fast_context(browser)

        while True:
            t0 = time.time()
            try:
                ensure_profile_running()

                if not load_page(page):
                    load_fails += 1
                    print("site did not load, fail count", load_fails)
                    if load_fails == 1:
                        update_backend_status_async(
                            "RUNNING",
                            event_type="ERROR",
                            message="Appointment site did not load after three attempts.",
                        )
                    if load_fails >= 5:
                        print("5 consecutive load failures; exiting to self-chain on a fresh IP...")
                        update_backend_status(
                            "RUNNING",
                            event_type="ERROR",
                            message="Site unreachable on this runner IP; rotating to a fresh runner.",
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
                    with PROFILE_LOCK:
                        city, service_match = CITY, SERVICE_MATCH
                    services = get_services(page, city)
                    stamp = time.strftime("%H:%M:%S")
                    print(f"[{stamp}] {city} services:", services)

                    if TEST_MODE:
                        notify(f"TEST: {city} services right now: {services or 'none'}", blocking=True)
                    elif services and AUTOFILL:
                        match = next(
                            (s for s in services if service_match.lower() in s.lower()),
                            None,
                        )
                        if match:
                            try:
                                if autofill_flow(
                                    page,
                                    match,
                                    deadline=start + max(LOOP_SECONDS, 0),
                                ):
                                    booked = True
                                    _write_flag("booked.flag", "1")
                                    update_backend_status("BOOKED")
                                else:
                                    try:
                                        page.context.clear_cookies()
                                    except Exception:
                                        pass
                                    notify("Auto-fill stopped (CAPTCHA failed). Continuing to monitor...")
                            except WafBlocked:
                                raise
                            except SessionExpired as se:
                                print(f"[{time.strftime('%H:%M:%S')}] {se}")
                                try:
                                    page.context.clear_cookies()
                                except Exception:
                                    pass
                                update_backend_status_async(
                                    "RUNNING",
                                    event_type="SESSION_EXPIRED",
                                    message=str(se),
                                )
                            except NoDatesAvailable as nda:
                                print(f"[{time.strftime('%H:%M:%S')}] {nda} Continuing continuous loop...")
                                try:
                                    page.context.clear_cookies()
                                except Exception:
                                    pass
                                if time.time() - last_no_dates_notice > REALERT:
                                    update_backend_status_async(
                                        "RUNNING",
                                        event_type="NO_DATES_YET",
                                        message=f"{nda} Bot remains RUNNING and checking continuously.",
                                    )
                                    notify(f"Estonia {city}: {nda} Continuing continuous monitoring...")
                                    last_no_dates_notice = time.time()
                            except MonitoringStopped:
                                raise
                            except RuntimeError as e:
                                print(f"[{time.strftime('%H:%M:%S')}] Fatal profile/form error: {e}")
                                set_telemetry(stage="ERROR", captcha_armed=False)
                                update_backend_status(
                                    "ERROR",
                                    error_message=str(e),
                                    event_type="ERROR",
                                    message=f"Fatal form error: {e}",
                                )
                                try:
                                    send_photo(
                                        page.screenshot(full_page=True),
                                        f"Fatal form error: {e}",
                                        stage="error",
                                        blocking=True,
                                    )
                                except Exception:
                                    pass
                                notify(f"Fatal form error: {e}\nFix profile details and restart.", blocking=True)
                                _write_flag("stopped.flag", f"fatal: {e}")
                                break
                            except Exception as e:
                                print(f"[{time.strftime('%H:%M:%S')}] Auto-fill transient error: {e}")
                                set_telemetry(stage="ERROR", captcha_armed=False)
                                update_backend_status_async(
                                    "RUNNING",
                                    error_message=str(e),
                                    event_type="ERROR",
                                    message=f"Transient automation error (retrying): {e}",
                                )
                                try:
                                    send_photo(
                                        page.screenshot(full_page=False),
                                        f"Transient auto-fill error: {e}",
                                        stage="error",
                                    )
                                except Exception:
                                    pass
                                notify(f"Transient auto-fill error (retrying): {e}")
            except WafBlocked as wb:
                waf_fails += 1
                print(
                    f"[{time.strftime('%H:%M:%S')}] {wb} "
                    f"(waf_fails={waf_fails}, rotation={WAF_ROTATIONS}/{MAX_WAF_ROTATIONS})"
                )
                if waf_fails >= 2:
                    if WAF_ROTATIONS + 1 >= MAX_WAF_ROTATIONS:
                        msg = (
                            f"F5 WAF blocked {MAX_WAF_ROTATIONS} consecutive GitHub runner IPs "
                            f"for {PROFILE_ID}; stopping to avoid infinite loop."
                        )
                        print(msg)
                        update_backend_status("ERROR", error_message=msg, event_type="ERROR", message=msg)
                        notify(msg, blocking=True)
                        _write_flag("stopped.flag", "waf blocked all rotations")
                        break
                    print("F5 WAF rejected this runner IP twice; rotating immediately to a fresh runner...")
                    _write_flag("waf_rotate.flag", "1")
                    update_backend_status(
                        "RUNNING",
                        event_type="ERROR",
                        message=f"F5 WAF rejected runner IP ({WAF_ROTATIONS + 1}/{MAX_WAF_ROTATIONS}); rotating.",
                    )
                    break
                try:
                    page.close()
                    context.close()
                except Exception:
                    pass
                context, page = create_fast_context(browser)
                continue
            except KeyboardInterrupt:
                interrupted = True
                elapsed = int(time.monotonic() - run_started_at)
                print(
                    f"[{time.strftime('%H:%M:%S')}] Runner canceled/interrupted after {elapsed}s uptime "
                    "(leaving stopped.flag unset so check.yml verifies backend status)."
                )
                break
            except MonitoringStopped as e:
                print(e)
                _write_flag("stopped.flag", "profile stopped")
                break
            except Exception as e:
                print(f"[{time.strftime('%H:%M:%S')}] Check error:", e)

            if booked or TEST_MODE or LOOP_SECONDS <= 0:
                break
            if time.time() - start + INTERVAL > LOOP_SECONDS:
                break
            time.sleep(max(0.5, INTERVAL - (time.time() - t0)))

        # Single shared 15s deadline for background uploads instead of 15s * N
        join_deadline = time.monotonic() + (2.0 if interrupted else 15.0)
        for t in upload_threads:
            remaining = join_deadline - time.monotonic()
            if remaining > 0:
                t.join(timeout=remaining)
        try:
            page.close()
            context.close()
        except Exception:
            pass
        browser.close()

    sync_stop.set()
    sync_thread.join(timeout=2)


if __name__ == "__main__":
    main()