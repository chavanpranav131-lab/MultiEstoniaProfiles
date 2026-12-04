"""
Estonian MFA booking monitor - v9.1 (Sub-Second Slot Capture: Pre-Filled Note, AJAX Calendar Polling, Pre-Solved Page 3 2Captcha, Single Page 3 Screenshot)
"""
import os, re, sys, threading, time, requests
from collections import deque
from twocaptcha import TwoCaptcha
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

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
URL = "https://broneering.mfa.ee/en/"
BACKEND_URL = os.environ["BACKEND_URL"].rstrip("/")
API_SECRET = os.environ["API_SECRET"]
PROFILE_ID = os.environ["PROFILE_ID"]
ACTIVE_RUN_ID = os.environ.get("GITHUB_RUN_ID")
API = f"https://api.telegram.org/bot{TOKEN}"
OUT = "debug"
os.makedirs(OUT, exist_ok=True)

solver = TwoCaptcha(TWOCAPTCHA_API_KEY, pollingInterval=1)

PROFILE = {}
LAST_PROFILE_CHECK = 0.0
LIVE_LOG_BUFFER = deque(maxlen=40)
LIVE_LOG_LOCK = threading.Lock()
STATUS_UPDATE_LOCK = threading.Lock()
ROLE = "MASTER"
DATES_OPEN = False
telegram_failed = False
upload_threads = []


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


class FollowerStandby(Exception):
    pass


def backend_headers():
    return {"Authorization": f"Bearer {API_SECRET}"}


def profile_stagger_seconds() -> float:
    digits = re.sub(r"\D", "", PROFILE_ID)
    idx = int(digits) if digits else sum(ord(c) for c in PROFILE_ID)
    return float((idx % 5) * 2.0)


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
    global LAST_PROFILE_CHECK
    if time.monotonic() - LAST_PROFILE_CHECK < 60:
        return
    if not load_backend_profile():
        raise MonitoringStopped(f"Profile {PROFILE_ID} is no longer RUNNING.")
    LAST_PROFILE_CHECK = time.monotonic()
    update_backend_status("RUNNING")


def check_city_signal():
    global DATES_OPEN, ROLE
    try:
        response = requests.get(
            f"{BACKEND_URL}/api/city/status",
            headers=backend_headers(),
            params={
                "city": CITY,
                "service_match": SERVICE_MATCH,
                "profile_id": PROFILE_ID,
            },
            timeout=10,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        if (
            isinstance(exc, requests.HTTPError)
            and exc.response is not None
            and exc.response.status_code == 409
        ):
            raise MonitoringStopped(f"Profile {PROFILE_ID} is no longer RUNNING.") from exc
        print(f"Could not check city watcher status: {exc}")
        ROLE = "FOLLOWER"
        DATES_OPEN = False
        return

    data = response.json()
    DATES_OPEN = bool(data.get("dates_open", False))
    ROLE = data.get("role", ROLE)


def report_empty_page3():
    try:
        response = requests.post(
            f"{BACKEND_URL}/api/city/empty-confirmed",
            headers=backend_headers(),
            json={
                "city": CITY,
                "service_match": SERVICE_MATCH,
                "profile_id": PROFILE_ID,
            },
            timeout=10,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        print(f"Could not report empty Page 3: {exc}")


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
    availability_checked=False,
    city=None,
    available_services=None,
):
    body = {
        "id": PROFILE_ID,
        "status": status,
        "active_run_id": ACTIVE_RUN_ID,
        "live_logs": current_live_logs(),
        "error_message": error_message,
        "event_type": event_type,
        "message": message,
        "availability_checked": availability_checked,
        "city": city,
        "available_services": available_services or [],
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
    while not stop_event.wait(12):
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
    context = browser.new_context(viewport={"width": 1280, "height": 1600})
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
        page.wait_for_timeout(100)
    except Exception:
        sel.select_option(label=label)
        for _ in range(12):
            page.wait_for_timeout(200)
            opts = [o.strip() for o in page.locator("#broneering_toiming option").all_inner_texts()]
            if [o for o in opts if o]:
                break

    opts = [o.strip() for o in page.locator("#broneering_toiming option").all_inner_texts()]
    return [o for o in opts if o]


def fill_field(page, key, value):
    key_lower = key.lower()
    loc = None

    inputs = page.locator("input[type='text'], input[type='email'], input[type='tel'], input:not([type])")
    mapping = {
        "first name": 0,
        "surname": 1,
        "date of birth": 2,
        "phone": 3,
        "e-mail": 4,
        "visa application number": 5
    }
    idx = mapping.get(key_lower, -1)
    if idx >= 0 and inputs.count() > idx:
        loc = inputs.nth(idx)

    if not loc or loc.count() == 0:
        loc = page.locator(f"xpath=//label[contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), '{key_lower}')]/following::input[1]")

    if not loc or loc.count() == 0:
        raise RuntimeError(f"field not found: {key}")

    el = loc.first
    el.scroll_into_view_if_needed()
    el.click()
    el.fill(str(value))
    if "birth" in key_lower:
        page.keyboard.press("Escape")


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


def solve_captcha_with_2captcha(page, stage, settle_ms=1000):
    try:
        if settle_ms > 0:
            page.wait_for_timeout(settle_ms)
        img_el = captcha_image(page)
        png_bytes = img_el.screenshot()
        captcha_text, captcha_id = solve_captcha_bytes_with_2captcha(png_bytes, stage)

        if len(captcha_text) >= 3:
            captcha_input(page).fill(captcha_text)
            return captcha_id
        else:
            if captcha_id:
                try:
                    solver.report(captcha_id, False)
                except Exception:
                    pass
            refresh_btn = page.get_by_role("button", name=re.compile("Uuenda|refresh|reload", re.I))
            if refresh_btn.count() > 0:
                refresh_btn.first.click()
    except Exception as e:
        print(f"2Captcha error on {stage}: {e}")
    return None


def click_next(page, name_pat="next page|book the appointment", wait_ms=1500):
    page.get_by_role("button", name=re.compile(name_pat, re.I)).first.click()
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


def pick_first_slot(page, max_forward_months=3):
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

    found_day = False
    for month_offset in range(max_forward_months + 1):
        for s in day_selectors:
            days = page.locator(s)
            if days.count() > 0:
                print(f"Found selectable date at month offset +{month_offset}")
                days.first.click()
                broadcast_dates_open()
                found_day = True
                break
        if found_day:
            break

        if month_offset < max_forward_months:
            clicked_next = False
            for ns in next_month_selectors:
                nxt = page.locator(ns)
                if nxt.count() > 0 and nxt.first.is_visible():
                    nxt.first.click()
                    page.wait_for_timeout(180)
                    clicked_next = True
                    break
            if not clicked_next:
                break

    if not found_day:
        raise NoDatesAvailable(
            f"No selectable calendar dates were available across the current + next {max_forward_months} months."
        )

    times = page.locator("input[type=checkbox]:not([disabled]):not(:checked)")
    try:
        times.first.wait_for(state="visible", timeout=2500)
    except Exception:
        pass
    if times.count() == 0:
        raise NoDatesAvailable("Date selected, but no free time slots were available.")
    times.first.check()


def wait_for_dates_on_page3(page, deadline=None):
    """
    Polls Page 3 calendar fast (~1.0s) via AJAX month toggle while pre-solving the Page 3 2Captcha
    in a background thread so submission takes < 0.5s with zero 2Captcha wait when a slot opens.
    """
    last_page3_notice = 0.0
    reported_empty = False
    pre_solved = {"code": None, "id": None, "src": None, "solving": False}
    pre_lock = threading.Lock()

    def start_presolve():
        try:
            img_el = captcha_image(page)
            src = img_el.get_attribute("src") or ""
            with pre_lock:
                if pre_solved["solving"] or (pre_solved["code"] and pre_solved["src"] == src):
                    return
                pre_solved["solving"] = True
            png_bytes = img_el.screenshot()

            def _worker():
                try:
                    code, cid = solve_captcha_bytes_with_2captcha(png_bytes, "page3_presolve")
                    with pre_lock:
                        if len(code) >= 3:
                            pre_solved["code"] = code
                            pre_solved["id"] = cid
                            pre_solved["src"] = src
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
        ensure_profile_running()

        if not is_page3_ready(page):
            raise SessionExpired(
                "Session expired or redirected away from Page 3; returning to monitor to re-authenticate."
            )

        # Pre-fill note immediately while waiting so zero time is wasted when a slot appears
        fill_page3_note(page)

        try:
            pick_first_slot(page, max_forward_months=3)
            with pre_lock:
                if pre_solved["code"]:
                    return {"code": pre_solved["code"], "id": pre_solved["id"]}
            return None
        except NoDatesAvailable as no_dates:
            if not reported_empty:
                report_empty_page3()
                check_city_signal()
                reported_empty = True
                if ROLE == "FOLLOWER" and not DATES_OPEN:
                    raise FollowerStandby(
                        "Another runner is monitoring Page 3; switching to backend-only standby."
                    )
            if deadline is not None and time.time() >= deadline:
                raise NoDatesAvailable(
                    f"{no_dates} Workflow window ended; the next run will check again."
                ) from no_dates

            # Pre-solve the Page 3 CAPTCHA via 2Captcha in the background while waiting
            start_presolve()

            stamp = time.strftime("%H:%M:%S")
            if time.time() - last_page3_notice > REALERT:
                update_backend_status(
                    "RUNNING",
                    event_type="NO_DATES_YET",
                    message=(
                        f"{no_dates} Polling Page 3 directly with pre-solved CAPTCHA armed."
                    ),
                )
                notify(
                    f"Estonia {CITY}: {no_dates} "
                    "Polling Page 3 directly with pre-solved CAPTCHA armed."
                )
                last_page3_notice = time.time()

            # Reset calendar view via AJAX (<) without invalidating CAPTCHA;
            # full page reload every 45s keeps the server session alive.
            if time.monotonic() - last_full_reload >= 45.0:
                print(f"[{stamp}] Keep-alive Page 3 reload...")
                with pre_lock:
                    pre_solved["code"] = None
                    pre_solved["id"] = None
                    pre_solved["src"] = None
                try:
                    page.reload(wait_until="domcontentloaded", timeout=40000)
                except PlaywrightTimeoutError as error:
                    print(f"Page 3 reload timed out; retrying: {error}")
                last_full_reload = time.monotonic()
                page.wait_for_timeout(400)
            else:
                prev_btn = page.locator(".flatpickr-prev-month:not(.flatpickr-disabled), .ui-datepicker-prev:not(.ui-state-disabled)")
                for _ in range(3):
                    if prev_btn.count() > 0 and prev_btn.first.is_visible():
                        prev_btn.first.click()
                        page.wait_for_timeout(100)
                page.wait_for_timeout(1000)


def autofill_flow(page, service_label, deadline=None):
    ensure_profile_running()
    page.locator("#broneering_toiming").select_option(label=service_label)
    page.wait_for_timeout(100)

    refresh_btn = page.get_by_role("button", name=re.compile("Uuenda|refresh|reload", re.I))
    if refresh_btn.count() > 0:
        refresh_btn.first.click()
        page.wait_for_timeout(800)

    # Page 1 -> 2Captcha -> Next -> Verify Page 2 advance (up to 3 tries)
    success = False
    for attempt in range(1, 4):
        ensure_profile_running()
        print(f"Page 1 CAPTCHA attempt {attempt}/3")
        captcha_id = solve_captcha_with_2captcha(
            page,
            f"page1_attempt_{attempt}",
            settle_ms=600,
        )
        if not captcha_id:
            update_backend_status(
                "RUNNING",
                event_type="CAPTCHA_RETRY",
                message=f"Page 1 CAPTCHA solver retry ({attempt}/3).",
            )
            continue

        send_photo(
            page.screenshot(full_page=False),
            f"Page 1 filled by script (attempt {attempt}/3)",
            stage="page1",
        )

        click_next(page, "next page", wait_ms=1200)

        is_page2 = page.locator("input[type='text'], input[type='email'], input[type='tel'], input:not([type])").count() >= 3
        if is_page2:
            try:
                solver.report(captcha_id, True)
            except Exception:
                pass
            success = True
            break
        else:
            print(f"Page 1 CAPTCHA rejected or didn't advance (attempt {attempt}).")
            try:
                solver.report(captcha_id, False)
            except Exception:
                pass
            send_photo(
                page.screenshot(full_page=False),
                f"Page 1 CAPTCHA rejected / page did not advance (attempt {attempt}/3). Retrying.",
                stage="page1_retry",
            )
            try:
                if page.locator("#broneering_toiming").count() > 0:
                    page.locator("#broneering_toiming").select_option(label=service_label)
            except Exception:
                pass

    if not success:
        notify("Auto-fill failed: Page 1 CAPTCHA rejected after 3 attempts.")
        update_backend_status(
            "RUNNING",
            event_type="ERROR",
            message="Page 1 CAPTCHA was rejected after 3 attempts.",
        )
        return False

    # Page 2 -> Personal details -> Next
    try:
        for key, val in PROFILE.items():
            if not val:
                raise RuntimeError(f"missing profile value for '{key}'")
            fill_field(page, key, val)
        send_photo(
            page.screenshot(full_page=False),
            "Page 2 filled by script (2Captcha)",
            stage="page2",
        )
        click_next(page, "next page", wait_ms=800)
    except (MonitoringStopped, requests.RequestException):
        raise
    except Exception as e:
        send_photo(page.screenshot(full_page=False), f"Page 2 Error: {e}", stage="error")
        raise e

    # Page 3: Wait for slot (with note pre-filled & CAPTCHA pre-solved via 2Captcha) -> Instant Submit
    presolved_captcha = wait_for_dates_on_page3(page, deadline)
    fill_page3_note(page)

    success_final = False
    for attempt in range(1, 4):
        print(f"Final CAPTCHA attempt {attempt}/3")
        if attempt == 1 and presolved_captcha and presolved_captcha.get("code"):
            captcha_text = presolved_captcha["code"]
            captcha_id = presolved_captcha["id"]
            print(f"[final_attempt_1] Using pre-solved 2Captcha '{captcha_text}' -> 0ms solver wait!")
            captcha_input(page).fill(captcha_text)
        else:
            captcha_id = solve_captcha_with_2captcha(
                page,
                f"final_attempt_{attempt}",
                settle_ms=100,
            )
            if not captcha_id:
                continue

        # Capture viewport screenshot buffer in memory BEFORE clicking submit, upload in background AFTER clicking!
        pre_submit_shot = page.screenshot(full_page=False)
        click_next(page, "book the appointment", wait_ms=1000)
        send_photo(
            pre_submit_shot,
            f"Page 3 submitted: date, note & CAPTCHA filled (attempt {attempt}/3)",
            stage="before_submit",
        )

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
            success_final = True
            break
        elif page1_visible:
            raise SessionExpired(
                "Session expired during final submission (redirected to Page 1 without confirmation); re-authenticating."
            )
        elif slot_taken:
            remaining_times = page.locator("input[type=checkbox]:not([disabled]):not(:checked)")
            if remaining_times.count() > 0:
                print("Selected time slot was taken; grabbing next available time slot immediately...")
                remaining_times.first.check()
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
                f"Final CAPTCHA rejected / submission failed (attempt {attempt}/3). Retrying.",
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

    send_photo(
        page.screenshot(full_page=True),
        "CONFIRMED: Final booking confirmation page",
        stage="confirmed",
        blocking=True,
    )
    body = page.inner_text("body")[:600].replace("\n", " ")
    notify(f"Booking submitted automatically via 2Captcha! Page says: {body}")
    return True


def load_page(page):
    for attempt in range(3):
        try:
            ensure_profile_running()
            page.goto(URL, wait_until="domcontentloaded", timeout=40000)
            page.wait_for_selector("#broneering_esindus", timeout=30000)
            return True
        except (MonitoringStopped, requests.RequestException):
            raise
        except Exception as e:
            print(f"Load attempt {attempt + 1} failed:", e)
            page.wait_for_timeout(3000)
    return False


def main():
    global DATES_OPEN, LAST_PROFILE_CHECK, ROLE
    try:
        profile_running = load_backend_profile()
    except requests.RequestException:
        with open(f"{OUT}/stopped.flag", "w", encoding="utf-8") as flag:
            flag.write("backend unavailable")
        raise
    if not profile_running:
        print(f"Profile {PROFILE_ID} is not RUNNING; stopping runner.")
        with open(f"{OUT}/stopped.flag", "w", encoding="utf-8") as flag:
            flag.write("profile stopped")
        return
    LAST_PROFILE_CHECK = time.monotonic()
    try:
        update_backend_status("RUNNING")
    except MonitoringStopped:
        with open(f"{OUT}/stopped.flag", "w", encoding="utf-8") as flag:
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
    last_availability_report = 0.0
    last_no_dates_notice = 0.0
    last_follower_notice = 0.0
    last_key, last_alert, load_fails, booked = None, 0.0, 0, False

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context, page = create_fast_context(browser)

        while True:
            t0 = time.time()
            follower_standby = False
            try:
                ensure_profile_running()

                if AUTOFILL and not TEST_MODE:
                    check_city_signal()
                    if ROLE == "FOLLOWER" and not DATES_OPEN:
                        follower_standby = True
                        stamp = time.strftime("%H:%M:%S")
                        if time.time() - last_follower_notice >= 60:
                            print(
                                f"[{stamp}] Standby as FOLLOWER for "
                                f"{CITY} / {SERVICE_MATCH} (0 portal hits, 0 CAPTCHAs)."
                            )
                            last_follower_notice = time.time()
                        if time.time() - start + 1.5 > LOOP_SECONDS:
                            break
                        time.sleep(1.5)
                        continue

                if not load_page(page):
                    load_fails += 1
                    print("site did not load, fail count", load_fails)
                    if load_fails == 1:
                        update_backend_status(
                            "RUNNING",
                            event_type="ERROR",
                            message="Appointment site did not load after three attempts.",
                        )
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
                    services = get_services(page, CITY)
                    stamp = time.strftime("%H:%M:%S")
                    print(f"[{stamp}] {CITY} services:", services)
                    if (
                        services is not None
                        and time.monotonic() - last_availability_report >= 60
                    ):
                        update_backend_status(
                            "RUNNING",
                            availability_checked=True,
                            city=CITY,
                            available_services=services,
                        )
                        last_availability_report = time.monotonic()

                    if TEST_MODE:
                        notify(f"TEST: {CITY} services right now: {services or 'none'}")
                    elif services:
                        last_key = tuple(sorted(services))

                        if AUTOFILL:
                            match = next((s for s in services
                                          if SERVICE_MATCH.lower() in s.lower()), None)
                            if not match:
                                pass
                            elif ROLE == "FOLLOWER" and not DATES_OPEN:
                                follower_standby = True
                                if time.time() - last_follower_notice >= 60:
                                    print(
                                        f"[{stamp}] Standby as FOLLOWER for "
                                        f"{CITY} / {SERVICE_MATCH}; waiting for the master signal."
                                    )
                                    last_follower_notice = time.time()
                            else:
                                try:
                                    if autofill_flow(
                                        page,
                                        match,
                                        deadline=start + max(LOOP_SECONDS, 0),
                                    ):
                                        booked = True
                                        with open(f"{OUT}/booked.flag", "w", encoding="utf-8") as flag:
                                            flag.write("1")
                                        update_backend_status("BOOKED")
                                    else:
                                        notify("Auto-fill stopped (2Captcha failed). Continuing to monitor...")
                                except SessionExpired as se:
                                    print(f"[{stamp}] {se}")
                                    update_backend_status(
                                        "RUNNING",
                                        event_type="SESSION_EXPIRED",
                                        message=str(se),
                                    )
                                except FollowerStandby as standby:
                                    print(f"[{stamp}] {standby}")
                                    ROLE = "FOLLOWER"
                                    follower_standby = not DATES_OPEN
                                except NoDatesAvailable as nda:
                                    print(f"[{stamp}] {nda} Continuing continuous loop...")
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
            except MonitoringStopped as e:
                print(e)
                with open(f"{OUT}/stopped.flag", "w", encoding="utf-8") as flag:
                    flag.write("profile stopped")
                break
            except requests.RequestException as e:
                print(f"Backend API request failed: {e}")
                with open(f"{OUT}/stopped.flag", "w", encoding="utf-8") as flag:
                    flag.write("backend unavailable")
                sys.exit(1)
            except Exception as e:
                print("Check error:", e)

            if booked or TEST_MODE or LOOP_SECONDS <= 0:
                break
            if time.time() - start + INTERVAL > LOOP_SECONDS:
                break
            wait_interval = 1.5 if follower_standby else INTERVAL
            time.sleep(max(1.0, wait_interval - (time.time() - t0)))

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