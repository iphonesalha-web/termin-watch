#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
termin_book.py — الحجز بضغطة من Telegram (والكابتشا يكتبها صاحب البوت بنفسه).

  • تنبيه المراقب يحمل أزرار «احجز». الضغط يرسل callback إلى هذا البوت.
  • البوت يفتح الموقع، يختار الموعد، يملأ النموذج من profile.json،
    ثم يرسل صورة الكابتشا وينتظر ردّك بالأحرف، ثم يضغط زر الحجز ويرسل صورة النتيجة.
  • لا يحجز أبداً بدون ضغطك وبدون كتابتك للكابتشا.

الأوامر في Telegram:
  /test     تجربة كاملة على أقرب موعد متاح، تتوقف قبل زر الحجز الأخير (لا حجز)
  /profile  عرض البيانات المحفوظة
  /cancel   إلغاء الحجز الجاري

التشغيل على الـ Pi (خدمة termin-bot):
  python termin_book.py            البوت
  python termin_book.py --setup    إدخال البيانات الشخصية (profile.json)
"""

import argparse
import datetime as dt
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from playwright.sync_api import sync_playwright

import termin_watch as tw

APP_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_FILE = os.path.join(APP_DIR, "profile.json")
SHOT_DIR = os.path.join(APP_DIR, "shots")

TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

CAPTCHA_WAIT = 180        # ثوانٍ لانتظار ردّك على الكابتشا
CAPTCHA_TRIES = 3

SUBMIT_WORDS = ["Termin reservieren", "Reservieren", "Termin buchen", "Buchen",
                "Verbindlich", "Absenden", "Abschließen", "Bestätigen"]
SUCCESS_WORDS = ["erfolgreich", "Vielen Dank", "gebucht", "reserviert", "Buchungsnummer",
                 "Vorgangsnummer", "Bestätigung"]

PROFILE_FIELDS = [
    ("anrede", "Anrede (Herr / Frau) — اتركه فارغاً إن لم يُطلب"),
    ("vorname", "Vorname (الاسم الأول)"),
    ("nachname", "Nachname (اسم العائلة)"),
    ("geburtsdatum", "Geburtsdatum بصيغة TT.MM.JJJJ مثل 05.03.1985"),
    ("email", "E-Mail"),
    ("telefon", "Telefon"),
    ("strasse", "Straße und Hausnummer — اختياري"),
    ("plz", "PLZ — اختياري"),
    ("ort", "Ort — اختياري"),
]

# عزل الأرقام داخل النص العربي حتى لا ينقلب ترتيبها
LRI, PDI = "⁦", "⁩"


def iso(s):
    return f"{LRI}{s}{PDI}"


def log(msg):
    tw.log(f"[bot] {msg}")


# ======================  Telegram (urllib فقط)  ======================

def tg(method, data=None, files=None, timeout=40):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    if files:
        boundary = uuid.uuid4().hex
        body = bytearray()
        for k, v in (data or {}).items():
            body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        for k, path in files.items():
            with open(path, "rb") as f:
                content = f.read()
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; "
                     f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: image/png\r\n\r\n").encode()
            body += content + b"\r\n"
        body += f"--{boundary}--\r\n".encode()
        req = urllib.request.Request(url, data=bytes(body),
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    else:
        payload = json.dumps(data or {}).encode()
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:200]
        log(f"Telegram {method} فشل: {e.code} {detail}")
        if method == "getUpdates" and e.code == 409:
            log("409: برنامج آخر يقرأ رسائل نفس البوت، أو للبوت webhook مفعّل.")
            time.sleep(10)
        return {}
    except Exception as e:  # noqa: BLE001
        log(f"Telegram {method} فشل: {e}")
        return {}


def say(text):
    tg("sendMessage", {"chat_id": CHAT_ID, "text": text})


def photo(path, caption=""):
    if os.path.exists(path):
        tg("sendPhoto", {"chat_id": CHAT_ID, "caption": caption[:1000]}, files={"photo": path}, timeout=60)
    else:
        say(caption)


# ======================  البيانات الشخصية  ======================

def load_profile():
    try:
        with open(PROFILE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return {}


def setup_profile():
    old = load_profile()
    print("\n===== بيانات الحجز =====")
    print("(Enter = إبقاء القيمة الحالية بين القوسين)\n")
    prof = {}
    for key, label in PROFILE_FIELDS:
        cur = old.get(key, "")
        v = input(f"{label} [{cur}]: ").strip()
        prof[key] = v or cur
    g = prof.get("geburtsdatum", "")
    if g and not re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", g):
        print("!! تاريخ الميلاد يجب أن يكون بصيغة TT.MM.JJJJ — أعد التشغيل وصحّحه.")
    tmp = PROFILE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, PROFILE_FILE)
    print(f"\nتم الحفظ في {PROFILE_FILE}")


# ======================  الصفحة  ======================

# يعلّم زر الموعد المطلوب (التاريخ + الساعة) بالسمة data-tw-pick ويُرجع عدد المطابقات.
PICK_JS = r"""
([want, wd]) => {
  const dateRe = new RegExp("(?:" + wd + ")\\s*,\\s*(\\d{2})\\.(\\d{2})\\.(\\d{4})");
  const timeRe = /^(\d{1,2}:\d{2})$/;
  const [wy, wm, wdd] = want.date.split("-");
  let cur = null, found = 0, header = null;
  document.querySelectorAll("[data-tw-pick]").forEach(e => e.removeAttribute("data-tw-pick"));
  for (const el of document.querySelectorAll("*")) {
    const t = (el.innerText || "").trim();
    if (!t || t.length > 90) continue;
    const m = t.length < 45 ? t.match(dateRe) : null;
    if (m) { cur = `${m[3]}-${m[2]}-${m[1]}`; if (cur === want.date && (!header || header.contains(el))) header = el; continue; }
    const tm = t.match(timeRe);
    if (!tm || cur !== want.date) continue;
    const v = tm[1].length === 5 ? tm[1] : "0" + tm[1];
    if (v !== want.time) continue;
    const tag = el.tagName.toLowerCase();
    const ok = (tag === "a" && (el.getAttribute("href") || el.getAttribute("onclick")))
            || (tag === "button" && !el.disabled)
            || (tag === "input" && ["submit","button"].includes(el.type) && !el.disabled);
    const cls = (el.className || "").toString().toLowerCase();
    const visible = el.getClientRects().length > 0;
    if (ok && visible && !/disabled|belegt|gesperrt|inactive/.test(cls)) { el.setAttribute("data-tw-pick", "1"); found++; }
  }
  document.querySelectorAll("[data-tw-head]").forEach(e => e.removeAttribute("data-tw-head"));
  if (header) header.setAttribute("data-tw-head", "1");
  return found;
}
"""

# يجمع كل خانات النموذج الظاهرة مع نص التسمية القريب منها.
FIELDS_JS = r"""
() => {
  const out = [];
  const els = document.querySelectorAll("input, select, textarea");
  let i = 0;
  for (const el of els) {
    const type = (el.type || el.tagName).toLowerCase();
    if (["hidden","submit","button","image","reset"].includes(type)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    let label = "";
    if (el.labels && el.labels.length) label = [...el.labels].map(l => l.innerText).join(" ");
    if (!label) label = el.getAttribute("aria-label") || el.placeholder || el.title || "";
    if (!label) {
      let p = el.parentElement, n = 0;
      while (p && n < 3 && !label) { const t = (p.innerText || "").trim(); if (t && t.length < 120) label = t; p = p.parentElement; n++; }
    }
    el.setAttribute("data-tw-f", String(i));
    out.push({ i, tag: el.tagName.toLowerCase(), type, name: el.name || "", id: el.id || "",
               label: label.replace(/\s+/g, " ").trim().slice(0, 120), required: !!el.required,
               options: el.tagName === "SELECT" ? [...el.options].map(o => o.text.trim()).slice(0, 12) : [] });
    i++;
  }
  return out;
}
"""


def classify(f):
    """يحدد معنى الخانة من التسمية والاسم والـ id."""
    lab = f["label"].lower()
    key = " ".join([lab, f["name"].lower(), f["id"].lower()])
    if f["type"] == "checkbox":
        if re.search(r"willige|einwillig|datenschutz|dsgvo|agb|consent", key):
            return "consent"
        return None
    if re.search(r"zeichenfolge|captcha|sicherheit", key):
        return "captcha"
    if re.search(r"bemerk|comment|hinweis|nachricht", key):
        return None
    if re.search(r"anrede|salutation|geschlecht|gender", key):
        return "anrede"
    if re.search(r"vorname|first.?name|given", key):
        return "vorname"
    if re.search(r"nachname|last.?name|familienname|surname", key):
        return "nachname"
    if re.search(r"e-?mail", key):
        return "email"
    if re.search(r"telefon|phone|mobil|handy", key):
        return "telefon"
    if re.search(r"\bplz\b|postleitzahl|zip", key):
        return "plz"
    if re.search(r"stra(ss|ß)e|street|hausnummer", key):
        return "strasse"
    if re.search(r"(^|\s)(wohn)?ort(\s|$)|\bcity\b|stadt", key):
        return "ort"
    if lab in ("tag", "dd") or re.search(r"(birth|geburt)\w*[_-]?(day|tag)\b|\bday\b", key):
        return "g_tag"
    if lab in ("monat", "mm") or re.search(r"\bmonth\b|monat", key):
        return "g_monat"
    if lab in ("jahr", "jjjj", "yyyy") or re.search(r"\byear\b|jahr", key):
        return "g_jahr"
    if re.search(r"geburt|birth", key):
        return "geburtsdatum"
    if lab.strip() in ("name", "name *") or f["name"].lower() == "name":
        return "nachname"
    return None


def profile_value(kind, prof):
    g = prof.get("geburtsdatum", "")
    parts = g.split(".") if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", g) else ["", "", ""]
    return {
        "g_tag": parts[0], "g_monat": parts[1], "g_jahr": parts[2], "geburtsdatum": g,
    }.get(kind, prof.get(kind, ""))


def launch(pw):
    args = {"headless": True}
    path = os.environ.get("CHROMIUM_PATH", "").strip()
    if not path:
        for cand in ("/usr/bin/chromium", "/usr/bin/chromium-browser"):
            if os.path.exists(cand):
                path = cand
                break
    if path:
        args["executable_path"] = path
        args["args"] = ["--no-sandbox", "--disable-dev-shm-usage"]
    return pw.chromium.launch(**args)


def shot(page, name, full=True):
    os.makedirs(SHOT_DIR, exist_ok=True)
    p = os.path.join(SHOT_DIR, f"{name}.png")
    try:
        page.screenshot(path=p, full_page=full)
    except Exception:  # noqa: BLE001
        pass
    return p


CAPTCHA_IMG_JS = r"""
() => {
  // أكبر صورة تحت عنوان «Sicherheitsfrage» (صورة الأحرف، لا أيقونة الصوت الصغيرة)
  const lab = [...document.querySelectorAll("*")].find(e =>
      (e.innerText || "").trim().startsWith("Sicherheitsfrage") && (e.innerText || "").length < 40);
  const top = lab ? lab.getBoundingClientRect().top + window.scrollY : -1;
  let best = -1, area = 0;
  document.querySelectorAll("img").forEach((im, i) => {
    const r = im.getBoundingClientRect();
    const y = r.top + window.scrollY, a = r.width * r.height;
    const s = (im.src + im.alt + im.id + im.className).toLowerCase();
    const near = top >= 0 && y >= top - 5 && y <= top + 260;
    if ((near || s.includes("captcha")) && a > area && r.width >= 60) { area = a; best = i; }
  });
  return best;
}
"""

# يضغط زر «صورة جديدة» 🔄 بجانب الكابتشا
REFRESH_JS = r"""
() => {
  const re = /reload|refresh|neu|aktualis|another|andere/i;
  for (const el of document.querySelectorAll("a, button, img, i, span, input[type=image]")) {
    const s = [el.title, el.getAttribute("aria-label"), el.alt, el.className && el.className.toString(),
               el.getAttribute("onclick"), el.id].join(" ");
    if (re.test(s) && el.getClientRects().length) { el.click(); return true; }
  }
  return false;
}
"""


def captcha_shot(page, cap_idx=None):
    """صورة منطقة «Sicherheitsfrage» كاملة: من عنوانها حتى خانة الإدخال (فيها صورة الأحرف)."""
    os.makedirs(SHOT_DIR, exist_ok=True)
    p = os.path.join(SHOT_DIR, "captcha.png")
    try:
        idx = page.evaluate(CAPTCHA_IMG_JS)
        if idx is not None and idx >= 0:
            img = page.locator("img").nth(idx)
            img.scroll_into_view_if_needed(timeout=3000)
            page.wait_for_timeout(250)
            img.screenshot(path=p)
            return p
    except Exception as e:  # noqa: BLE001
        log(f"captcha img فشل: {e}")
    try:
        inp = page.locator(f'[data-tw-f="{cap_idx}"]') if cap_idx is not None else None
        lab = page.get_by_text("Sicherheitsfrage", exact=False).first
        (inp or lab).scroll_into_view_if_needed(timeout=3000)
        page.wait_for_timeout(300)
        lb = lab.bounding_box()
        ib = inp.bounding_box() if inp is not None else None
        vw = page.viewport_size or {"width": 430, "height": 1100}
        if lb:
            top = max(0, lb["y"] - 8)
            bottom = (ib["y"] + ib["height"] + 8) if ib else lb["y"] + 140
            if bottom - top < 60:
                bottom = top + 140
            page.screenshot(path=p, clip={"x": 0, "y": top, "width": vw["width"],
                                          "height": min(bottom - top, vw["height"] - top)})
            return p
    except Exception as e:  # noqa: BLE001
        log(f"captcha clip فشل: {e}")
    # احتياط: أكبر صورة في الصفحة يُرجَّح أنها الكابتشا
    try:
        idx = page.evaluate("""() => { let best=-1, area=0;
            document.querySelectorAll('img').forEach((im,i)=>{ const r=im.getBoundingClientRect();
              const a=r.width*r.height; const s=(im.src+im.alt+im.id+im.className).toLowerCase();
              if (s.includes('captcha') && a>area){area=a;best=i;} }); return best; }""")
        if idx >= 0:
            page.locator("img").nth(idx).screenshot(path=p)
            return p
    except Exception:  # noqa: BLE001
        pass
    page.screenshot(path=p, full_page=False)
    return p


def pick_slot(page, date, time_):
    want = {"date": date, "time": time_}
    n = page.evaluate(PICK_JS, [want, tw.WEEKDAYS])
    if not n:
        # اليوم قد يكون مطويّاً: نضغط على عنوانه ثم نبحث من جديد
        try:
            page.locator("[data-tw-head]").first.click(timeout=4000)
            page.wait_for_timeout(900)
        except Exception:  # noqa: BLE001
            pass
        n = page.evaluate(PICK_JS, [want, tw.WEEKDAYS])
    if not n:
        return False
    page.locator("[data-tw-pick]").first.click(timeout=8000)
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(1500)
    # نافذة «Hinweis … Möchten Sie mit diesen Eingaben fortfahren?» ← نضغط «Ja»
    for role in ("button", "link"):
        if tw.click_safe(page, role, "Ja", timeout=4000, exact=True):
            break
    else:
        tw.click_safe(page, "button", "OK", timeout=2000)
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(1800)
    return True


def on_form(page):
    """هل وصلنا إلى نموذج البيانات (لا صفحة المواعيد)؟"""
    try:
        body = page.inner_text("body")
    except Exception:  # noqa: BLE001
        return False
    return bool(re.search(r"Zeichenfolge|Sicherheitsfrage|Vorname|Nachname|E-?Mail", body)) and \
        page.locator("input[name=filter_date_from]").count() == 0


def fill_form(page, prof):
    """يملأ ما يعرفه، ويُرجع (الخانات، قائمة الناقص الإلزامي، خانة الكابتشا)."""
    fields = page.evaluate(FIELDS_JS)
    missing, captcha_idx = [], None
    dob_order = ["g_tag", "g_monat", "g_jahr"]
    dob_seen = 0
    for f in fields:
        kind = classify(f)
        # ثلاث خانات تحت تسمية واحدة «Tag Monat Jahr»: نوزّعها بالترتيب
        if kind is None and f["type"] in ("text", "number", "tel", "select-one") and \
                re.search(r"tag.{0,20}monat.{0,20}jahr", f["label"], re.I) and dob_seen < 3:
            kind = dob_order[dob_seen]
            dob_seen += 1
        elif kind in dob_order:
            dob_seen = dob_order.index(kind) + 1
        loc = page.locator(f'[data-tw-f="{f["i"]}"]')
        f["kind"] = kind
        try:
            if kind == "captcha":
                captcha_idx = f["i"]
                continue
            if kind == "consent":
                check_box(page, loc)
                continue
            if not kind:
                if f["required"] and f["type"] != "checkbox":
                    missing.append(f["label"] or f["name"])
                continue
            val = profile_value(kind, prof)
            if not val:
                if f["required"]:
                    missing.append(f["label"] or kind)
                continue
            if f["tag"] == "select":
                try:
                    loc.select_option(label=val, timeout=3000)
                except Exception:  # noqa: BLE001
                    loc.select_option(value=val, timeout=3000)
            else:
                loc.fill(val, timeout=3000)
            loc.evaluate("e => { e.dispatchEvent(new Event('change', {bubbles: true})); e.blur(); }")
        except Exception as e:  # noqa: BLE001
            missing.append(f"{f['label'] or f['name']} ({str(e)[:40]})")
    return fields, missing, captcha_idx


def check_box(page, loc):
    """خانة اختيار مخفية بتصميم خاص: نجرب check ثم الضغط على التسمية ثم JS."""
    if loc.is_checked():
        return
    try:
        loc.check(timeout=2500, force=True)
    except Exception:  # noqa: BLE001
        pass
    if loc.is_checked():
        return
    try:
        el_id = loc.get_attribute("id")
        if el_id:
            page.locator(f'label[for="{el_id}"]').first.click(timeout=2500)
    except Exception:  # noqa: BLE001
        pass
    if loc.is_checked():
        return
    loc.evaluate("el => { if (!el.checked) el.click(); "
                 "if (!el.checked) { el.checked = true; "
                 "el.dispatchEvent(new Event('change', {bubbles: true})); } }")
    if not loc.is_checked():
        raise RuntimeError("تعذّر تفعيل خانة الموافقة")


def find_submit(page):
    """يرجع (locator, نص الزر) لزر الحجز النهائي دون الضغط عليه."""
    for w in SUBMIT_WORDS:
        for role in ("button", "link"):
            loc = page.get_by_role(role, name=w, exact=False)
            if loc.count():
                return loc.first, w
    loc = page.locator("input[type=submit], button[type=submit]")
    n = loc.count()
    for i in range(n - 1, -1, -1):
        el = loc.nth(i)
        txt = (el.inner_text() if el.evaluate("e => e.tagName") == "BUTTON"
               else el.get_attribute("value") or "").strip()
        if not re.search(r"zurück|abbrechen|back", txt, re.I):
            return el, txt or "submit"
    return None, None


def click_submit(page):
    loc, txt = find_submit(page)
    if loc is None:
        return None
    loc.click(timeout=6000)
    return txt


# ======================  الحجز  ======================

class Booking:
    def __init__(self):
        self.lock = threading.Lock()
        self.answers = queue.Queue()
        self.cancel = threading.Event()
        self.waiting = False

    def busy(self):
        return self.lock.locked()

    def wait_answer(self):
        self.waiting = True
        try:
            end = time.time() + CAPTCHA_WAIT
            while time.time() < end and not self.cancel.is_set():
                try:
                    return self.answers.get(timeout=1)
                except queue.Empty:
                    pass
            return None
        finally:
            self.waiting = False

    def run(self, date, time_, dry=False):
        if not self.lock.acquire(blocking=False):
            say("⏳ هناك حجز جارٍ الآن. انتظر انتهاءه أو أرسل /cancel")
            return
        self.cancel.clear()
        while not self.answers.empty():
            self.answers.get_nowait()
        try:
            self._run(date, time_, dry)
        except Exception as e:  # noqa: BLE001
            log(f"خطأ في الحجز: {e}")
            say(f"❌ توقف الحجز بسبب خطأ:\n{str(e)[:300]}")
        finally:
            self.lock.release()

    def _run(self, date, time_, dry):
        prof = load_profile()
        if not prof.get("nachname"):
            say("⚠️ بياناتك غير محفوظة بعد. على الـ Pi نفّذ:\n"
                "cd ~/termin-watch && .venv/bin/python termin_book.py --setup")
            return
        d_txt = iso(f"{date[8:10]}.{date[5:7]}.{date[:4]} {time_}") if date != "*" else ""
        say("🧪 تجربة بدون حجز على أقرب موعد متاح…" if date == "*" else
            ("🧪 تجربة (بدون حجز): " if dry else "🟡 أبدأ حجز ") + d_txt + " …")
        with sync_playwright() as pw:
            browser = launch(pw)
            ctx = browser.new_context(locale="de-DE", viewport={"width": 430, "height": 1100},
                                      device_scale_factor=3)
            page = ctx.new_page()
            try:
                tw.goto_suggest(page)
                if date == "*":                       # /test: أقرب موعد متاح
                    slots = tw.read_slots(page, "9999-12-31")
                    if not slots:
                        say("لا توجد مواعيد متاحة الآن للتجربة.")
                        return
                    date = min(slots)
                    time_ = slots[date][0]
                    d_txt = iso(f"{date[8:10]}.{date[5:7]}.{date[:4]} {time_}")
                    say(f"أجرّب على أقرب موعد: {d_txt}")
                if not pick_slot(page, date, time_):
                    say(f"😕 الموعد {d_txt} لم يعد متاحاً.")
                    return
                if not on_form(page):
                    photo(shot(page, "not_form"), "⚠️ لم أصل إلى نموذج البيانات بعد اختيار الموعد — هذه الصفحة:")
                    return
                if self.cancel.is_set():
                    say("أُلغي.")
                    return

                for attempt in range(1, CAPTCHA_TRIES + 1):
                    fields, missing, cap = fill_form(page, prof)
                    if missing:
                        say("⚠️ خانات إلزامية لم أعرف كيف أملؤها:\n• " + "\n• ".join(missing[:8]))
                    if dry:
                        report = [f"{f['kind'] or '—'} ← {f['label'][:40] or f['name']}"
                                  + (" *" if f["required"] else "") for f in fields]
                        _, btn_txt = find_submit(page)
                        photo(shot(page, "dry_form"), "🧪 النموذج بعد التعبئة (لم أضغط حجز).\n"
                              + (f"زر الحجز الذي سأضغطه: «{btn_txt}»" if btn_txt else "⚠️ لم أجد زر الحجز"))
                        say("الخانات التي وجدتها:\n" + "\n".join(report[:30]))
                        say("✅ انتهت التجربة. لم يُحجز شيء.")
                        return
                    if cap is None:
                        photo(shot(page, "no_captcha"), "لم أجد خانة الكابتشا — هذه الصفحة:")
                        return
                    photo(captcha_shot(page, cap),
                          f"🔐 اكتب الأحرف التي في الصورة (عندك {iso(CAPTCHA_WAIT // 60)} دقائق)"
                          + ("" if attempt == 1 else f" — محاولة {iso(attempt)}")
                          + "\n/new صورة أخرى أوضح — /cancel للإلغاء")
                    ans = self.wait_answer()
                    while ans == "__NEW__":
                        if page.evaluate(REFRESH_JS):
                            page.wait_for_timeout(1200)
                            photo(captcha_shot(page, cap), "🔄 صورة جديدة — اكتب الأحرف أو /new مرة أخرى")
                        else:
                            say("لم أجد زر تحديث الصورة. حاول قراءة الصورة الحالية.")
                        ans = self.wait_answer()
                    if ans is None:
                        say("⌛ انتهى الوقت أو أُلغي. لم يُحجز شيء.")
                        return
                    cap_loc = page.locator(f'[data-tw-f="{cap}"]')
                    cap_loc.fill(ans.strip(), timeout=3000)
                    cap_loc.evaluate("e => { e.dispatchEvent(new Event('change', {bubbles: true})); e.blur(); }")
                    page.wait_for_timeout(600)
                    btn = click_submit(page)
                    if not btn:
                        photo(shot(page, "no_button"), "لم أجد زر الحجز — هذه الصفحة:")
                        return
                    page.wait_for_load_state("domcontentloaded")
                    page.wait_for_timeout(2500)
                    body = page.inner_text("body")
                    if any(w.lower() in body.lower() for w in SUCCESS_WORDS) and \
                            not re.search(r"zeichenfolge.{0,40}(falsch|ungültig|nicht korrekt)", body, re.I | re.S):
                        extra = ""
                        if re.search(r"E-?Mail.{0,80}(bestätig|Link)", body, re.I | re.S):
                            extra = "\n📧 قد يطلب الموقع تأكيداً من بريدك — افتح البريد الآن واضغط الرابط."
                        photo(shot(page, "result"), f"✅ تم الحجز {d_txt}{extra}")
                        return
                    if page.locator(f'[data-tw-f="{cap}"]').count() or \
                            re.search(r"zeichenfolge|sicherheitsfrage", body, re.I):
                        say("❌ الأحرف غير صحيحة على ما يبدو. هذه صورة جديدة…")
                        continue
                    photo(shot(page, "unknown"), "⚠️ لست متأكداً من النتيجة — هذه الصفحة بعد الضغط:")
                    return
                say("❌ فشلت محاولات الكابتشا. لم يُحجز شيء.")
            finally:
                ctx.close()
                browser.close()


# ======================  حلقة البوت  ======================

def bot_loop():
    if not TOKEN or not CHAT_ID:
        raise SystemExit("TELEGRAM_TOKEN / TELEGRAM_CHAT_ID مفقودة")
    bk = Booking()
    offset = None
    log("البوت يعمل.")
    while True:
        q = {"timeout": 30, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            q["offset"] = offset
        res = tg("getUpdates", q, timeout=45)
        if res and not res.get("ok", True):
            log(f"getUpdates رفض: {res}")
        for u in res.get("result", []):
            offset = u["update_id"] + 1
            log(f"وصل تحديث: {list(k for k in u if k != 'update_id')} "
                f"من {((u.get('message') or u.get('callback_query') or {}).get('from') or {}).get('id')}")
            cq = u.get("callback_query")
            if cq:
                if str(cq["from"]["id"]) != CHAT_ID:
                    continue
                data = cq.get("data", "")
                tg("answerCallbackQuery", {"callback_query_id": cq["id"],
                                           "text": "جاري الحجز…" if not bk.busy() else "حجز آخر جارٍ"})
                m = re.fullmatch(r"b\|(\d{4}-\d{2}-\d{2})\|(\d{2}:\d{2})", data)
                if m:
                    threading.Thread(target=bk.run, args=(m.group(1), m.group(2)), daemon=True).start()
                continue
            msg = u.get("message") or {}
            if str((msg.get("chat") or {}).get("id")) != CHAT_ID:
                continue
            text = (msg.get("text") or "").strip()
            if not text:
                continue
            if text.startswith("/cancel"):
                bk.cancel.set()
                say("تم طلب الإلغاء.")
            elif text.startswith("/test"):
                threading.Thread(target=bk.run, args=("*", "", True), daemon=True).start()
            elif text.startswith("/profile"):
                p = load_profile()
                say("بياناتك المحفوظة:\n" + "\n".join(f"{k}: {iso(v)}" for k, v in p.items() if v)
                    if p else "لا توجد بيانات. نفّذ termin_book.py --setup على الـ Pi.")
            elif text.startswith("/new"):
                if bk.waiting:
                    bk.answers.put("__NEW__")
                else:
                    say("لا توجد كابتشا تنتظر الآن.")
            elif text.startswith("/"):
                say("الأوامر: /test تجربة بدون حجز — /profile بياناتك — /cancel إلغاء")
            elif bk.waiting:
                bk.answers.put(text)
            else:
                say("لا يوجد حجز ينتظر كابتشا الآن. الأوامر: /test /profile /cancel")
        if not res:
            time.sleep(5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--setup", action="store_true", help="إدخال البيانات الشخصية")
    args = ap.parse_args()
    os.chdir(APP_DIR)
    if args.setup:
        setup_profile()
        return
    bot_loop()


if __name__ == "__main__":
    main()
