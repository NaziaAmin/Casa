import io
import math
import os
import time
from datetime import date

import httpx
from dotenv import load_dotenv
from flask import Flask, redirect, render_template_string, request, session
from PIL import Image, ImageDraw, ImageOps
from supabase import create_client

load_dotenv()
app = Flask(__name__)
app.secret_key = os.environ["FLASK_SECRET"]
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = "RENDER" in os.environ  # HTTPS only when online
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 MB per save

FLAGS = {"smokes": "I smoke", "pets": "I have a pet",
         "no_smokers": "Dealbreaker: no smokers", "no_pets": "Dealbreaker: no pets"}


def storage(method, path, **kwargs):
    headers = {"apikey": os.environ["SUPABASE_KEY"],
               "Authorization": f"Bearer {session['token']}", **kwargs.pop("headers", {})}
    url = f"{os.environ['SUPABASE_URL']}/storage/v1/object/{path}"
    return httpx.request(method, url, headers=headers, timeout=30, **kwargs)


def upload_photo(file, name):
    # Re-saving the picture removes hidden details such as GPS location
    image = ImageOps.exif_transpose(Image.open(file.stream)).convert("RGB")
    image.thumbnail((900, 900))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    storage("POST", f"photos/{session['user_id']}/{name}.jpg", content=out.getvalue(),
            headers={"Content-Type": "image/jpeg", "x-upsert": "true"}).raise_for_status()


def photo_url(user_id, name):
    reply = storage("POST", f"sign/photos/{user_id}/{name}.jpg", json={"expiresIn": 3600})
    if reply.status_code != 200:
        return None
    return os.environ["SUPABASE_URL"] + "/storage/v1" + reply.json()["signedURL"]

# column: (question, answers, weight out of 100)
QUESTIONS = {
    "clean": ("Cleanliness", ["Very tidy", "Relaxed"], 30),
    "sleep": ("Sleep", ["Early sleeper", "Night owl"], 25),
    "guests": ("Guests", ["Rarely", "Often"], 20),
    "food": ("Food", ["Vegetarian", "Non-vegetarian"], 15),
    "hobby": ("Free time", ["Films", "Fitness", "Music", "Reading"], 10),
}

CITIES = ["Delhi", "Gurugram", "Noida", "Mumbai", "Bengaluru", "Pune",
          "Hyderabad", "Chennai", "Kolkata", "Ahmedabad", "Jaipur", "Other"]

# Approximate centre of each Delhi area (latitude, longitude)
AREAS = {
    "Lajpat Nagar": (28.568, 77.243), "Amar Colony": (28.564, 77.243),
    "Defence Colony": (28.573, 77.232), "South Extension": (28.572, 77.221),
    "Malviya Nagar": (28.534, 77.210), "Saket": (28.525, 77.207),
    "Hauz Khas": (28.549, 77.200), "Satya Niketan": (28.588, 77.168),
    "Kalkaji": (28.539, 77.259), "Nehru Place": (28.549, 77.252),
    "Karol Bagh": (28.651, 77.190), "Rajendra Nagar": (28.641, 77.184),
    "Kamla Nagar": (28.681, 77.205), "GTB Nagar": (28.698, 77.207),
    "Mukherjee Nagar": (28.707, 77.211), "Laxmi Nagar": (28.630, 77.277),
    "Dwarka": (28.592, 77.046), "Rohini": (28.738, 77.115),
}


def distance_km(a, b):
    """Rough distance between two area centres, or None if unknown."""
    spots = {name.lower(): spot for name, spot in AREAS.items()}
    p, q = spots.get(a.strip().lower()), spots.get(b.strip().lower())
    if not p or not q:
        return None
    north = (p[0] - q[0]) * 111
    east = (p[1] - q[1]) * 111 * math.cos(math.radians(p[0]))
    return math.hypot(north, east)

STATES = """Andhra Pradesh,Arunachal Pradesh,Assam,Bihar,Chhattisgarh,Goa,Gujarat,Haryana,
Himachal Pradesh,Jharkhand,Karnataka,Kerala,Madhya Pradesh,Maharashtra,Manipur,Meghalaya,
Mizoram,Nagaland,Odisha,Punjab,Rajasthan,Sikkim,Tamil Nadu,Telangana,Tripura,Uttar Pradesh,
Uttarakhand,West Bengal,Andaman and Nicobar Islands,Chandigarh,
Dadra and Nagar Haveli and Daman and Diu,Delhi,Jammu and Kashmir,Ladakh,Lakshadweep,Puducherry"""
STATES = [name.strip() for name in STATES.split(",")]
RELIGIONS = ["Hindu", "Muslim", "Sikh", "Christian", "Buddhist", "Jain", "Parsi", "Other"]

# field: (label, choices, choice that means "skip")
PRIVATE = {
    "gender": ("I am", ["Woman", "Man"], "Prefer not to say"),
    "home_state": ("My home state", STATES, "Prefer not to say"),
    "religion": ("My religion", RELIGIONS, "Prefer not to say"),
    "want_state": ("Preferred home state", STATES, "Any"),
    "want_religion": ("Preferred religion", RELIGIONS, "Any"),
}

FRIENDLY = {"Invalid login credentials": "Wrong email or password. Try again or reset it.",
            "expired or is invalid": "That code is wrong or has expired. Ask for a new one.",
            "rate limit": "Too many tries. Please wait a few minutes.",
            "Wrong invite code": "That invite code is not right.",
            "Team is full": "That team already has 3 people."}


@app.template_filter("friendly")
def friendly(text):
    return next((nice for key, nice in FRIENDLY.items() if key in str(text)), text)

DAILY = [("Ideal Sunday?", "Sleep in", "Go out"), ("Dinner plan?", "Cook at home", "Order in"),
         ("Study or work spot?", "Cafe", "My room"), ("Pick a drink", "Chai", "Coffee"),
         ("Weekend evening?", "Movie night", "Night walk"), ("Dirty dishes?", "Wash now", "Wash later"),
         ("Better flat perk?", "Balcony", "Big kitchen")]

CONTACT = "casabusiness99@gmail.com"

def flat_type(p):
    owl = "Night Owl" if p["sleep"] else "Early Bird"
    tidy = "Chill Soul" if p["clean"] else "Neat Freak"
    return f"{['🎬', '💪', '🎧', '📚'][p['hobby']]} {owl} {tidy}"


def keep(result):
    session.permanent = True  # stay logged in after closing the app
    session["token"] = result.session.access_token
    session["refresh"] = result.session.refresh_token
    session["expires"] = result.session.expires_at


@app.before_request
def renew_login():
    if "token" not in session or session.get("expires", 0) > time.time() + 120:
        return None
    try:
        client = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
        keep(client.auth.refresh_session(session["refresh"]))
    except Exception:
        session.clear()  # cannot renew, so ask them to log in again
        return redirect("/")


def db():
    # A fresh client each time, so users never share a login
    client = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    if "token" in session:
        client.postgrest.auth(session["token"])
    return client


STYLE = """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Casa</title>
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" href="/icon-192.png">
<script>
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
document.addEventListener("submit", () => document.documentElement.classList.add("loading"));
addEventListener("pageshow", () => document.documentElement.classList.remove("loading"));
</script>
<meta name="theme-color" content="#6d28ff">
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;700&display=swap" rel="stylesheet">
<style>
*{box-sizing:border-box}
body{font-family:'Space Grotesk',system-ui,sans-serif;max-width:420px;margin:auto;padding:18px;background:#f6f3ff;color:#14121f;line-height:1.45}
h1{color:#6d28ff;font-size:2.4rem;margin:4px 0 10px}
h3{margin:22px 0 8px}
a{color:#6d28ff;font-weight:700}
nav{display:flex;gap:8px;overflow-x:auto;padding-bottom:6px}
nav a{white-space:nowrap;background:white;padding:8px 14px;border-radius:99px;text-decoration:none;color:#14121f}
nav a:hover{background:#c6ff3d}
form{margin:8px 0}
label{display:block;margin:10px 0 2px;font-weight:700}
input,select,button{font:inherit;width:100%;padding:13px;margin:5px 0;border-radius:14px;border:1px solid #c5cbe3;background:white;color:#14121f}
input[type=checkbox]{width:auto;margin-right:8px}
button{background:#6d28ff;border:0;color:white;font-weight:700;cursor:pointer}
input:focus,select:focus,button:focus,a:focus{outline:3px solid #c6ff3d}
form[action="/logout"] button,form[action="/delete"] button,button[value=leave],button[name=leave]{background:white;color:#6d28ff;border:2px solid #6d28ff}
.card{background:white;border-radius:22px;padding:18px;margin:14px 0;box-shadow:0 6px 18px #14121f18}
summary{cursor:pointer;color:#5a5f85}
img{display:block;max-width:100%}
body{background:linear-gradient(160deg,#efe8ff,#f6f3ff 45%,#f3ffd6);background-attachment:fixed;min-height:100vh}
h1{background:linear-gradient(90deg,#6d28ff,#ff4d8d);-webkit-background-clip:text;background-clip:text;color:transparent}
button{background:linear-gradient(90deg,#6d28ff,#ff4d8d);border-radius:99px;box-shadow:0 6px 14px #6d28ff44;transition:transform .15s,box-shadow .15s}
button:hover{transform:translateY(-2px);box-shadow:0 10px 20px #6d28ff55}
button:active{transform:scale(.97)}
.card{border-top:6px solid #ff4d8d}
.avatar{width:52px;height:52px;border-radius:50%;background:linear-gradient(135deg,#6c5ce7,#ff6f9c);color:white;display:grid;place-items:center;font-size:1.5rem;font-weight:700}
.hero{width:100%;margin:4px 0 12px}
h1{font-size:3.2rem;letter-spacing:-3px}
.poster{text-align:center;margin:4px 0 18px}
.poster h2{font-size:2.1rem;line-height:1.05;letter-spacing:-1.5px;margin:0 0 16px}
.poster span{display:inline-block;margin:5px 3px;padding:7px 13px;border:2px solid #14121f;border-radius:10px;box-shadow:3px 3px 0 #14121f;font-weight:700;font-size:.9rem;transform:rotate(var(--r))}
body{background:#f6f3ff}
h1 span{-webkit-text-fill-color:#9bd400;color:#9bd400}
#bar{position:fixed;top:0;left:0;height:4px;width:0;background:#c6ff3d;z-index:30}
.loading #bar{width:90%;transition:width 8s ease-out}
h1{text-align:center}
button.outline{background:white;color:#6d28ff;border:2px solid #6d28ff;box-shadow:none}
</style>
<div id="bar"></div><h1>casa<span>.</span></h1><p><b>{{ msg|friendly }}</b></p>
"""

LOGIN = STYLE + """
<div class="poster">
<h2>find your people,<br>not just a room.</h2>
<span style="--r:-4deg;background:#c6ff3d">early sleeper</span>
<span style="--r:3deg;background:#ff4d8d;color:white">chai &gt; coffee</span>
<span style="--r:-2deg;background:white">does the dishes</span>
<span style="--r:4deg;background:#14121f;color:white">no 3am calls</span>
</div>
<p id="confirmed" class="card" style="display:none;text-align:center"><b>✅ Email confirmed! Log in to set up your profile.</b></p>
<script>
// The email link brings people back with extra text in the address
if (location.hash.includes("type=signup") || location.search.includes("code=")) {
  document.getElementById("confirmed").style.display = "block";
}
</script>
<form method="post" class="card">
<label>Email<input name="email" type="email" placeholder="you@example.com" autocomplete="email" required></label>
<label>Password<input name="password" id="pw" type="password" placeholder="8+ characters" minlength="8" required></label>
<label style="font-weight:400"><input type="checkbox" onclick="pw.type = this.checked ? 'text' : 'password'">Show password</label>
<button name="action" value="login">Log in</button>
</form>
<p style="text-align:center"><a href="/forgot">Forgot password?</a></p>
<p style="text-align:center"><a href="mailto:casabusiness99@gmail.com">Contact us</a></p>
<p style="text-align:center">New to Casa? <a href="/signup">Create account</a></p>"""

SIGNUP = STYLE + """
<h3 style="text-align:center">Create your account</h3>
<form method="post" class="card">
<label>Email<input name="email" type="email" placeholder="you@example.com" autocomplete="email" required></label>
<label>Password<input name="password" type="password" placeholder="8+ characters" minlength="8" autocomplete="new-password" required></label>
<label style="font-weight:400;font-size:.9rem"><input type="checkbox" name="adult" required>I am 18 or older and accept the <a href="/privacy">privacy policy</a> and <a href="/child-safety">child safety standards</a></label>
<button name="action" value="signup">Create account</button>
</form>
<p style="text-align:center">Already have an account? <a href="/">Log in</a></p>"""

TABS = """<nav><a href="/matches"><svg viewBox="0 0 24 24"><path d="M12 3l2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5z"/></svg>Find</a><a href="/events"><svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="16" rx="4"/><path d="M3 10h18M8 3v4M16 3v4"/></svg>Plans</a><a href="/community"><svg viewBox="0 0 24 24"><circle cx="9" cy="8" r="3.5"/><path d="M2 20c1-8 13-8 14 0M16 5a3 3 0 010 6M18 14c3 1 4 3 4 6"/></svg>My Tribe</a><a href="/flat"><svg viewBox="0 0 24 24"><path d="M3 11l9-8 9 8M5 10v11h14V10M10 21v-6h4v6"/></svg>My flat</a><a href="/profile"><svg viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 21c1-9 15-9 16 0"/></svg>Profile</a></nav>
<style>
body{padding-bottom:calc(90px + env(safe-area-inset-bottom))}
nav{position:fixed;left:0;right:0;bottom:0;z-index:9;justify-content:space-around;gap:0;background:white;padding:8px 4px calc(8px + env(safe-area-inset-bottom));box-shadow:0 -4px 20px #14121f22}
nav a,nav a:hover{flex:1;display:flex;flex-direction:column;align-items:center;gap:2px;background:none;padding:4px 0;font-size:.7rem;color:#5a5f85}
nav a[href="/community"] svg{width:54px;height:54px;padding:13px;margin-top:-28px;border-radius:50%;background:#6d28ff;color:white;border:4px solid white;box-sizing:border-box}
nav a.on{color:#6d28ff}
nav svg{width:25px;height:25px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
nav a.on svg{fill:#e4d9ff}
nav a.on[href="/community"] svg{fill:none;background:#14121f;color:#c6ff3d}
.room{display:flex;flex-direction:column;gap:8px;max-height:52vh;overflow-y:auto;background:#ffffffaa;border-radius:22px;padding:12px}
.msg{align-self:flex-start;max-width:82%;background:white;border-radius:18px 18px 18px 4px;padding:8px 14px;overflow-wrap:anywhere}
.msg.mine{align-self:flex-end;background:#6d28ff;color:white;border-radius:18px 18px 4px 18px}
.msg small{display:block;opacity:.7;font-weight:700}
nav a{position:relative}
nav a.dot::after{content:"";position:absolute;top:2px;right:28%;width:10px;height:10px;border-radius:50%;background:#e5133a}
.card{animation:rise .35s ease both}
@keyframes rise{from{opacity:0;transform:translateY(12px)}}
progress{width:100%;height:12px;accent-color:#6d28ff}
.confetti{position:fixed;top:-12px;width:9px;height:14px;z-index:20;pointer-events:none;animation:fall 2.5s linear both}
@keyframes fall{to{transform:translateY(105vh) rotate(720deg)}}
nav a:active svg{transform:scale(1.3)}
nav svg{transition:transform .15s}
.send{display:flex;gap:8px}.send button{width:auto;padding:12px 20px}
</style>
<script>
document.querySelectorAll("nav a").forEach(a => { if (location.pathname.startsWith(a.getAttribute("href"))) a.className = "on"; });
document.addEventListener("DOMContentLoaded", () => { const r = document.getElementById("room"); if (r) r.scrollTop = r.scrollHeight; });
// Fetch new messages every 5 seconds without clearing what you are typing
setInterval(async () => {
  const room = document.getElementById("room");
  if (!room || document.hidden || room.querySelector("details[open]")) return;
  const html = await (await fetch(location.href)).text();
  const fresh = new DOMParser().parseFromString(html, "text/html").getElementById("room");
  if (fresh && fresh.innerHTML !== room.innerHTML) { room.innerHTML = fresh.innerHTML; room.scrollTop = room.scrollHeight; }
}, 5000);
// Red dot on Find when there is a new match or message
async function checkAlerts() {
  const data = await (await fetch("/alerts")).json();
  if (!data.who) return;
  const flatTab = document.querySelector('nav a[href="/flat"]');
  if (flatTab) flatTab.classList.toggle("dot", data.due > 0);
  const key = "seen-" + data.who;
  try {
    if (["/matches", "/chat"].some(p => location.pathname.startsWith(p))) localStorage.setItem(key, data.n);
    document.querySelector('nav a[href="/matches"]').classList.toggle("dot", data.n > Number(localStorage.getItem(key) || 0));
  } catch (e) {}
}
checkAlerts(); setInterval(checkAlerts, 30000);
// Confetti the first time you see your matches in a visit
document.addEventListener("DOMContentLoaded", () => {
  const count = document.querySelectorAll(".matched").length;
  try {
    if (!count || Number(sessionStorage.getItem("party") || 0) >= count) return;
    sessionStorage.setItem("party", count);
  } catch (e) { return; }
  for (let i = 0; i < 60; i++) {
    const bit = document.createElement("i");
    bit.className = "confetti";
    bit.style.left = Math.random() * 100 + "vw";
    bit.style.background = ["#6d28ff", "#c6ff3d", "#6c5ce7", "#2bb3a3"][i % 4];
    bit.style.animationDelay = Math.random() * 0.8 + "s";
    document.body.appendChild(bit);
    setTimeout(() => bit.remove(), 3500);
  }
});
</script>"""

PROFILE = STYLE + TABS + """
<h3>Your profile</h3>
{% if p %}{% set done = [p.get('bio'), p.get('metro'), p.get('move_in'), p.get('deposit') is not none, p.get('furnished') != 'Furnishing: any']|select|list|length %}
<div class="card"><b>Profile {{ 50 + done * 10 }}% complete</b><progress max="100" value="{{ 50 + done * 10 }}"></progress>
<small>Add your bio and room details under “more details”.</small></div>{% endif %}
{% if not p %}<div class="card"><b>3 easy steps</b><br>1. Fill the basics below<br>2. Find your matches<br>3. Tap Interested, then chat when it's mutual</div>{% endif %}
<form method="post" enctype="multipart/form-data">
<input name="name" placeholder="First name" value="{{ p.get('name', '') }}" required>
<select name="looking_for" required>
<option value="">Are you looking for a room?</option>
<option value="room" {% if p.get('looking_for') == 'room' %}selected{% endif %}>I need a room</option>
<option value="flatmate" {% if p.get('looking_for') == 'flatmate' %}selected{% endif %}>I have a room</option>
</select>
<label>City<select name="city">
{% for city in cities %}<option {% if p.get('city') == city %}selected{% endif %}>{{ city }}</option>{% endfor %}
</select></label>
<input name="area" list="areas" placeholder="Area, e.g. Lajpat Nagar" value="{{ p.get('area', '') }}" required>
<datalist id="areas">{% for a in areas %}<option value="{{ a }}">{% endfor %}</datalist>
<input name="budget" type="number" min="1" placeholder="Monthly budget or rent share" value="{{ p.get('budget', '') }}" required>
{% for key, q in questions.items() %}
<label>{{ q[0] }}<select name="{{ key }}" required>
<option value="">Choose one</option>
{% for answer in q[1] %}<option value="{{ loop.index0 }}" {% if p.get(key) == loop.index0 %}selected{% endif %}>{{ answer }}</option>{% endfor %}
</select></label>
{% endfor %}
<div class="card"><h3 style="margin-top:0">📸 Photos</h3>
<div style="display:flex;gap:8px">{% for url in my_photos %}<img src="{{ url }}" alt="Your uploaded photo" style="width:50%;height:140px;object-fit:cover;border-radius:14px">{% endfor %}</div>
<label>Your photo<input type="file" name="me_photo" accept="image/*"></label>
<label>Room photo<input type="file" name="room_photo" accept="image/*"></label>
<small>Pick a photo, then tap Save profile.</small></div>
<details><summary>Add more details (optional)</summary>
<input name="bio" maxlength="200" placeholder="About me, in one line" value="{{ p.get('bio') or '' }}">
<label>Show people within<select name="radius">
{% for r in [2, 5, 10, 0] %}<option value="{{ r }}" {% if p.get('radius', 0) == r %}selected{% endif %}>{{ r ~ ' km' if r else 'Whole city' }}</option>{% endfor %}
</select></label>
<label style="font-weight:400"><input type="checkbox" name="women_only" {% if p.get('women_only') %}checked{% endif %}>Match me with women only (for women)</label>
{% for key, f in private.items() %}
<label>{{ f[0] }}<select name="{{ key }}">
{% for choice in [f[2]] + f[1] %}<option {% if p.get(key) == choice %}selected{% endif %}>{{ choice }}</option>{% endfor %}
</select></label>
{% endfor %}
<h3>Room details</h3>
<input name="deposit" type="number" min="0" placeholder="Deposit (₹)" value="{{ p.get('deposit') if p.get('deposit') is not none else '' }}">
<select name="furnished">{% for c in ['Furnishing: any', 'Furnished', 'Semi-furnished', 'Unfurnished'] %}<option {% if p.get('furnished') == c %}selected{% endif %}>{{ c }}</option>{% endfor %}</select>
<label>Move-in date<input name="move_in" type="date" value="{{ p.get('move_in') or '' }}"></label>
<input name="metro" placeholder="Nearest metro" value="{{ p.get('metro') or '' }}">
{% for key, label in flags.items() %}<label><input type="checkbox" name="{{ key }}" style="width:auto" {% if p.get(key) %}checked{% endif %}> {{ label }}</label>{% endfor %}
</details>
<button>Save profile</button>
</form>
<p><a href="https://wa.me/?text={{ ('Find a flatmate on Casa: ' ~ request.host_url)|urlencode }}">📲 Invite friends on WhatsApp</a></p>
<form method="post" action="/pause"><button class="outline">{{ 'Show my profile again' if p.get('hidden') else 'I found a flatmate: pause my profile' }}</button></form>
<details><summary>Send feedback or report a bug</summary><form method="post" action="/feedback"><input name="body" maxlength="500" placeholder="What should be better?" required><button>Send</button></form></details>
<p><a href="mailto:casabusiness99@gmail.com">✉️ Contact us</a></p>
<form method="post" action="/logout"><button>Log out</button></form>
<form method="post" action="/delete">
<label><input type="checkbox" required style="width:auto"> Delete my account permanently</label>
<button>Delete account</button></form>"""


@app.route("/", methods=["GET", "POST"])
@app.route("/signup", methods=["GET", "POST"])
def login():
    msg = ""
    if request.method == "POST":
        creds = {"email": request.form["email"], "password": request.form["password"]}
        try:
            if request.form["action"] == "signup" and "adult" not in request.form:
                msg = "You must be 18+ and accept the privacy policy to sign up."
            elif request.form["action"] == "signup":
                result = db().auth.sign_up(creds)
                if result.session:  # email confirmation is off
                    keep(result)
                    session["user_id"] = result.user.id
                    return redirect("/profile")
                session["pending_email"] = creds["email"]
                return redirect("/verify")
            else:
                result = db().auth.sign_in_with_password(creds)
                keep(result)
                session["user_id"] = result.user.id
                return redirect("/profile")
        except Exception as e:
            msg = str(e)
            if "Email not confirmed" in msg:
                session["pending_email"] = creds["email"]
                return redirect("/verify")
    page = SIGNUP if request.path == "/signup" else LOGIN
    return render_template_string(page, msg=msg)


VERIFY = STYLE + """
<form method="post" class="card">
<p>Enter the code we emailed to <b>{{ email }}</b>. Check spam too.</p>
<input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="10" placeholder="Code" required>
<button>Verify</button>
</form>
<form method="post" class="card"><button name="resend" value="1">Send a new code</button></form>
<p><a href="/">Back to log in</a></p>"""


@app.route("/verify", methods=["GET", "POST"])
def verify():
    email = session.get("pending_email")
    if not email:
        return redirect("/")
    msg = ""
    if request.method == "POST":
        try:
            if "resend" in request.form:
                db().auth.resend({"type": "signup", "email": email})
                msg = "New code sent."
            else:
                code = request.form["code"].strip()
                result = db().auth.verify_otp({"email": email, "token": code, "type": "email"})
                session.pop("pending_email")
                keep(result)
                session["user_id"] = result.user.id
                return redirect("/profile")
        except Exception as e:
            msg = str(e)
    return render_template_string(VERIFY, msg=msg, email=email)


@app.route("/profile", methods=["GET", "POST"])
def profile():
    if "token" not in session:
        return redirect("/")
    msg = ""
    try:
        table = db().table("profiles")
        if request.method == "POST":
            data = {k: request.form[k] for k in ("name", "looking_for", "city", "area", "budget", "radius", *QUESTIONS)}
            data["id"] = session["user_id"]
            data.update({k: k in request.form for k in FLAGS})
            data["deposit"] = request.form["deposit"] or None
            data["move_in"] = request.form["move_in"] or None
            data["furnished"] = request.form["furnished"]
            data["metro"] = request.form["metro"]
            data["bio"] = request.form["bio"]
            table.upsert(data).execute()
            for name in ("me", "room"):
                file = request.files.get(f"{name}_photo")
                if file and file.filename:
                    upload_photo(file, name)
            extra = {k: request.form[k] for k in PRIVATE}
            extra["women_only"] = "women_only" in request.form and extra["gender"] == "Woman"
            db().table("private_details").upsert({"id": session["user_id"], **extra}).execute()
            msg = "Saved!"
        rows = db().table("profiles").select("*").eq("id", session["user_id"]).execute().data
        extra = db().table("private_details").select("*").eq("id", session["user_id"]).execute().data
        if rows and extra:
            rows[0].update(extra[0])
    except Exception as e:
        if "JWT expired" in str(e):
            session.clear()
            return redirect("/")
        return render_template_string(STYLE, msg=str(e))
    if not rows and not msg:
        msg = "🎉 Welcome to Casa! Fill in your profile to see your matches."
    my_photos = [u for u in (photo_url(session["user_id"], n) for n in ("me", "room")) if u] if rows else []
    return render_template_string(PROFILE, my_photos=my_photos, msg=msg, p=rows[0] if rows else {}, questions=QUESTIONS, cities=CITIES, areas=AREAS, private=PRIVATE, flags=FLAGS)


MATCHES = STYLE + TABS + """
<h3>Find</h3>
{% if waiting %}<div class="card" style="background:#c6ff3d"><b>👀 {{ waiting }} interested in you.</b> Tap Interested on people you like to find out who.</div>{% endif %}
<p><a href="/saved">★ My shortlist and compare</a></p>
<details><summary>Stay safe</summary><p>Meet first in a public place, tell someone where you are going, and never pay a deposit before seeing the flat.</p></details>
{% for m in matches %}
<div class="card">
<div style="display:flex;gap:12px;align-items:center"><span class="avatar">{{ m.name[:1]|upper }}</span><h3 style="margin:0;flex:1">{{ m.name }}</h3>
<span style="background:#c6ff3d;border-radius:99px;padding:8px 12px;font-weight:bold">⚡ {{ m.score }}%</span></div>
{% if m.near %}<small>{{ m.near }}</small>{% endif %}

{% for url in m.photos %}<img src="{{ url }}" alt="Photo" loading="lazy" style="width:100%;border-radius:10px;margin-top:8px">{% endfor %}
{% if m.college %}<p><b>🎓 College email</b></p>{% endif %}
<p><b>{{ m.type }}</b></p>
{% if m.bio %}<p>“{{ m.bio }}”</p>{% endif %}
<details><summary>Why this match?</summary>{% for q, yours, theirs in m.compare %}<p><b>{{ q }}</b> {{ '✅' if yours == theirs else '⚠️' }}<br>You: {{ yours }} · {{ m.name }}: {{ theirs }}</p>{% endfor %}</details>
<form method="post" action="/save"><input type="hidden" name="to_id" value="{{ m.id }}"><button class="outline">{{ '★ Saved (tap to remove)' if m.id in saved else '☆ Save to shortlist' }}</button></form>
<p>{% if m.deposit is not none %}Deposit ₹{{ m.deposit }}. {% endif %}{% if m.furnished and m.furnished != 'Furnishing: any' %}{{ m.furnished }}. {% endif %}{% if m.move_in %}Move in {{ m.move_in }}. {% endif %}{% if m.metro %}Metro: {{ m.metro }}{% endif %}</p>
<p>{{ m.area }}, {{ m.city }}, ₹{{ m.budget }} a month<br>You both: {{ m.same|join(', ') or 'nothing in common yet' }}</p>
{% if m.id in mutual %}<p class="matched"><b>It's a match!</b> <a href="/chat/{{ m.id }}">Chat</a></p>
{% elif m.id in liked %}<p>Interest saved.</p>
{% else %}<form method="post" action="/interested"><input type="hidden" name="to_id" value="{{ m.id }}"><button>Interested</button></form>{% endif %}
<details><summary>Block or report</summary><form method="post" action="/block"><input type="hidden" name="to_id" value="{{ m.id }}">
<input name="reason" maxlength="500" placeholder="Reason, if reporting (optional)">
<button name="action" value="block">Block</button>
<button name="action" value="report">Report and block</button></form></details>
</div>
{% else %}<div class="card"><p><b>No matches yet.</b></p><p>Try a wider radius or check your budget.</p><a href="/profile">Edit my profile</a></div>{% endfor %}"""


@app.route("/matches")
def matches():
    if "token" not in session:
        return redirect("/")
    try:
        client = db()
        rows = client.table("profiles").select("*").execute().data
        mine = client.table("likes").select("to_id").eq("from_id", session["user_id"]).execute().data
        liked = [r["to_id"] for r in mine]
        mutual = client.rpc("mutual_matches", {}).execute().data
        allowed = client.rpc("compatible_ids", {}).execute().data
        college = client.rpc("college_ids", {}).execute().data
        waiting = client.rpc("interest_count", {}).execute().data
        saved = [r["to_id"] for r in client.table("shortlist").select("to_id").execute().data]
    except Exception as e:
        return render_template_string(STYLE, msg=str(e))
    me = next((r for r in rows if r["id"] == session["user_id"]), None)
    if me is None:
        return redirect("/profile")

    found = []
    for other in rows:
        if other["looking_for"] == me["looking_for"]:
            continue  # room seekers only see room holders, and vice versa
        if other["city"] != me["city"]:
            continue  # only people in the same city
        if other["hidden"]:
            continue  # paused profile
        if other["id"] not in allowed:
            continue  # doesn't fit one person's preferences
        seeker, holder = (me, other) if me["looking_for"] == "room" else (other, me)
        if holder["budget"] > seeker["budget"]:
            continue  # rent share is more than the seeker can pay
        near = ""
        km = distance_km(me["area"], other["area"]) if me["city"] == "Delhi" else None
        if me["city"] == "Delhi" and me["radius"]:
            if km is None or km > me["radius"]:
                continue
        if km is not None:
            near = next((f"Within {r} km" for r in (2, 5, 10) if km <= r), "Over 10 km away")
        if (me["no_smokers"] and other["smokes"]) or (other["no_smokers"] and me["smokes"]):
            continue
        if (me["no_pets"] and other["pets"]) or (other["no_pets"] and me["pets"]):
            continue
        score, same = 0, []
        for key, (_, answers, weight) in QUESTIONS.items():
            if other[key] == me[key]:
                score += weight
                same.append(answers[me[key]])
        compare = [(q, a[me[k]], a[other[k]]) for k, (q, a, _) in QUESTIONS.items()]
        found.append({**other, "score": score, "same": same, "near": near, "compare": compare, "type": flat_type(other),
                      "college": other["id"] in college})

    found.sort(key=lambda m: m["score"], reverse=True)
    for m in found:
        m["photos"] = [u for u in (photo_url(m["id"], "me"), photo_url(m["id"], "room")) if u]
    return render_template_string(MATCHES, msg="", matches=found, waiting=waiting, saved=saved, liked=liked, mutual=mutual)


@app.post("/interested")
def interested():
    if "token" not in session:
        return redirect("/")
    like = {"from_id": session["user_id"], "to_id": request.form["to_id"]}
    try:
        db().table("likes").upsert(like, ignore_duplicates=True).execute()
    except Exception as e:
        return render_template_string(STYLE, msg=str(e))
    return redirect("/matches")


CHAT = STYLE + TABS + """
<h3>Chat with {{ name }}</h3>
<details><summary>Block or report {{ name }}</summary><form method="post" action="/block"><input type="hidden" name="to_id" value="{{ other }}">
<input name="reason" maxlength="500" placeholder="Reason (optional)">
<button name="action" value="block">Block</button><button name="action" value="report">Report and block</button></form></details>
<div id="room" class="room">{% for m in messages %}<div class="msg {{ 'mine' if m.from_id == me }}">{{ m.body }}</div>
{% else %}<p>Say hi!</p>{% endfor %}</div>
<details {% if not messages %}open{% endif %}><summary>Icebreakers</summary><form method="post">
{% for line in ['How do you like to split chores?', 'What is your usual daily routine?', 'How often do you have guests over?', 'When are you planning to move?'] %}<button class="outline" name="body" value="{{ line }}">{{ line }}</button>{% endfor %}
</form></details>
<form method="post">
<input name="body" placeholder="Message" maxlength="500" autocomplete="off" required>
<button>Send</button>
</form>
<p><a href="">Check for new messages</a></p>"""


@app.route("/chat/<uuid:other>", methods=["GET", "POST"])
def chat(other):
    if "token" not in session:
        return redirect("/")
    other, me = str(other), session["user_id"]
    try:
        client = db()
        if other not in client.rpc("mutual_matches", {}).execute().data:
            return redirect("/matches")
        if request.method == "POST":
            message = {"from_id": me, "to_id": other, "body": request.form["body"]}
            client.table("messages").insert(message).execute()
            return redirect(request.path)
        person = client.table("profiles").select("name").eq("id", other).execute().data
        messages = (client.table("messages").select("*")
                    .or_(f"from_id.eq.{other},to_id.eq.{other}")
                    .order("id").execute().data)
    except Exception as e:
        return render_template_string(STYLE, msg=str(e))
    return render_template_string(CHAT, msg="", name=person[0]["name"], me=me, messages=messages, other=other)


@app.post("/block")
def block():
    if "token" not in session:
        return redirect("/")
    me, other = session["user_id"], request.form["to_id"]
    try:
        client = db()
        if request.form["action"] == "report":
            report = {"from_id": me, "reported_id": other, "reason": request.form["reason"]}
            client.table("reports").insert(report, returning="minimal").execute()
        client.table("blocks").upsert({"from_id": me, "to_id": other}, ignore_duplicates=True).execute()
    except Exception as e:
        return render_template_string(STYLE, msg=str(e))
    return redirect("/matches")


@app.post("/delete")
def delete_account():
    if "token" not in session:
        return redirect("/")
    try:
        mine = [f"{session['user_id']}/{n}.jpg" for n in ("me", "room")]
        storage("DELETE", "photos", json={"prefixes": mine}).raise_for_status()
        db().rpc("delete_my_account", {}).execute()
    except Exception as e:
        return render_template_string(STYLE, msg=str(e))
    session.clear()
    return redirect("/")


COMMUNITY = STYLE + TABS + """
<h3>My Tribe near {{ area }}</h3>
<p>{{ count }} other(s) within 2 km have joined.</p>
{% if joined %}
{% for idea in ideas %}<form method="post"><p>💡 {{ idea[0] }}</p><input type="hidden" name="body" value="{{ idea[1] }}"><button>Post this plan</button></form>{% endfor %}
<p><a href="/events">📍 See plans near you or start one</a></p>
<div class="card"><b>Today’s question: {{ daily[0] }}</b>
<form method="post" class="send">{% for a in daily[1:] %}<button class="outline" style="flex:1" name="body" value="{{ daily[0] }} I pick: {{ a }}">{{ a }}</button>{% endfor %}</form></div>
<div id="room" class="room">
{% for p in posts|reverse %}<div class="msg {{ 'mine' if p.from_id == me }}"><small>{{ p.name }}</small>{{ p.body }}
{% if p.from_id != me %}<details><summary>Report</summary><form method="post" action="/block"><input type="hidden" name="to_id" value="{{ p.from_id }}"><input type="hidden" name="reason" value="Community post {{ p.id }}"><button name="action" value="report">Report and block</button></form></details>{% else %}<details><summary style="color:white">⋯</summary><form method="post" action="/remove"><input type="hidden" name="kind" value="posts"><button class="outline" name="id" value="{{ p.id }}">Delete</button></form></details>{% endif %}</div>
{% else %}<p>No messages yet. Say hi!</p>{% endfor %}</div>
<form method="post" class="send"><input name="body" maxlength="500" placeholder="Message the group" autocomplete="off" required><button>Send</button></form>
<form method="post"><button name="leave" value="1">Leave my tribe</button></form>
{% else %}
<p>Join to see posts. Members can see your first name on anything you post.</p>
<form method="post"><button name="join" value="1">Join</button></form>
{% endif %}"""


@app.route("/community", methods=["GET", "POST"])
def community():
    if "token" not in session:
        return redirect("/")
    me = session["user_id"]
    try:
        client = db()
        rows = client.table("profiles").select("*").execute().data
        mine = next((r for r in rows if r["id"] == me), None)
        if mine is None:
            return redirect("/profile")
        if request.method == "POST":
            if "join" in request.form or "leave" in request.form:
                client.table("profiles").update({"community": "join" in request.form}).eq("id", me).execute()
            else:
                client.table("posts").insert({"from_id": me, "body": request.form["body"]}).execute()
            return redirect("/community")

        def nearby(other):
            if other["city"] != mine["city"]:
                return False
            if other["area"].strip().lower() == mine["area"].strip().lower():
                return True
            km = distance_km(mine["area"], other["area"])
            return mine["city"] == "Delhi" and km is not None and km <= 2

        members = {r["id"]: r["name"] for r in rows if r["community"] and nearby(r)}
        posts = client.table("posts").select("*").order("id", desc=True).limit(200).execute().data
        posts = [{**p, "name": members[p["from_id"]]} for p in posts if p["from_id"] in members]
        plans = ["a movie outing", "a morning walk", "a jam session", "a cafe reading hour"]
        ideas = []
        for number, hobby in enumerate(QUESTIONS["hobby"][1]):
            fans = sum(1 for r in rows if r["id"] in members and r["hobby"] == number)
            if fans >= 2:
                plan = plans[number]
                ideas.append((f"{fans} members like {hobby.lower()}. How about {plan}?",
                              f"Anyone up for {plan} this weekend?"))
    except Exception as e:
        return render_template_string(STYLE, msg=str(e))
    return render_template_string(COMMUNITY, daily=DAILY[date.today().toordinal() % len(DAILY)], ideas=ideas, msg="", area=mine["area"], me=me, posts=posts,
                                  joined=mine["community"], count=len([i for i in members if i != me]))


AGREEMENT = {"rent_split": "Rent and deposit split", "chores": "Chores",
             "guests": "Guests", "notice": "Notice before moving out",
             "splitwise": "Splitwise group invite link"}

FLAT = STYLE + TABS + """
{% if not flat %}
<p>Team up with up to 2 others. One person creates a team and shares the code.</p>
<form method="post"><button name="do" value="create">Create a team</button></form>
<form method="post"><input name="code" placeholder="Invite code" required><button name="do" value="join">Join a team</button></form>
{% else %}
<p><b>Team:</b> {{ names.values()|join(', ') }}<br>Invite code: {{ flat.code }}</p>
<h3>Team chat</h3>
<div id="room" class="room">{% for m in chat %}<div class="msg {{ 'mine' if m.from_id == me }}"><small>{{ names.get(m.from_id, 'Former teammate') }}</small>{{ m.body }}</div>
{% else %}<p>No messages yet.</p>{% endfor %}</div>
<form method="post" class="send"><input name="body" maxlength="500" placeholder="Message your team" autocomplete="off" required><button name="do" value="chat">Send</button></form>
<h3>Flat agreement</h3>
<form method="post">{% for key, label in agreement.items() %}<label>{{ label }}<input name="{{ key }}" value="{{ flat[key] or '' }}" maxlength="300"></label>{% endfor %}
<button name="do" value="agreement">Save agreement</button></form>
<h3>Money requests</h3>
{% set mine_due = asks|selectattr('to_id', 'equalto', me)|rejectattr('paid')|list %}
{% if mine_due %}<div class="card" style="background:#c6ff3d"><b>🔔 You have {{ mine_due|length }} unpaid request(s).</b></div>{% endif %}
<p><small>Everyone in your team can see all requests.</small></p>
{% if names|length > 1 %}<form method="post" class="card">
<select name="to_id" required><option value="">Ask whom?</option>{% for id, name in names.items() %}{% if id != me %}<option value="{{ id }}">{{ name }}</option>{% endif %}{% endfor %}</select>
<input name="what" maxlength="100" placeholder="What for?" required>
<input name="amount" type="number" min="1" step="0.01" placeholder="Amount (₹)" required>
<input name="upi" maxlength="80" placeholder="Your UPI ID (optional, team can see it)">
<button name="do" value="ask">Send request</button></form>
{% else %}<p>Once a flatmate joins, you can ask them for money here.</p>{% endif %}
{% for r in asks %}<div class="card"><b>{{ names.get(r.from_id, 'Former teammate') }}</b> asked <b>{{ names.get(r.to_id, 'Former teammate') }}</b> for ₹{{ r.amount }}<br>{{ r.what }}
{% if r.upi %}<br>UPI: <b>{{ r.upi }}</b>{% endif %}
{% if r.paid %}<br>✅ Marked paid{% elif me in (r.from_id, r.to_id) %}<form method="post"><input type="hidden" name="ask_id" value="{{ r.id }}"><button name="do" value="paid" class="outline">Mark as paid</button></form>{% else %}<br>⏳ Pending{% endif %}</div>{% endfor %}
<h3>Expenses</h3>
{% if flat.splitwise and flat.splitwise.startswith(('https://www.splitwise.com/', 'https://splitwise.com/')) %}
<p><a href="{{ flat.splitwise }}" target="_blank" rel="noopener">💸 Open our Splitwise group</a></p>
{% else %}<p><small>Use Splitwise? Paste your group’s invite link in the flat agreement above and save.</small></p>{% endif %}
<form method="post"><input name="what" placeholder="What for?" maxlength="100" required>
<input name="amount" type="number" min="1" step="0.01" placeholder="Amount you paid (₹)" required>
<button name="do" value="expense">Add</button></form>
{% for e in expenses %}<p>{{ names[e.paid_by] }} paid ₹{{ e.amount }} for {{ e.what }}</p>{% endfor %}
<h3>Balances (split equally)</h3>
{% for id, b in balances.items() %}<p>{{ names[id] }} {{ 'gets back' if b >= 0 else 'owes' }} ₹{{ '%.2f' % b|abs }}</p>{% endfor %}
<form method="post"><button name="do" value="leave">Leave team</button></form>
{% endif %}"""


@app.route("/flat", methods=["GET", "POST"])
def flat():
    if "token" not in session:
        return redirect("/")
    me = session["user_id"]
    try:
        client = db()
        if request.method == "POST":
            do = request.form["do"]
            mine = client.table("flats").select("id").execute().data
            if do == "create":
                client.rpc("create_flat", {}).execute()
            elif do == "join":
                client.rpc("join_flat", {"invite": request.form["code"].strip()}).execute()
            elif do == "leave":
                client.table("flat_members").delete().eq("user_id", me).execute()
            elif do == "chat":
                note = {"flat_id": mine[0]["id"], "from_id": me, "body": request.form["body"]}
                client.table("flat_messages").insert(note).execute()
            elif do == "ask":
                ask = {"flat_id": mine[0]["id"], "from_id": me, "to_id": request.form["to_id"],
                       "what": request.form["what"], "amount": float(request.form["amount"]),
                       "upi": request.form["upi"].strip() or None}
                client.table("money_requests").insert(ask).execute()
            elif do == "paid":
                client.table("money_requests").update({"paid": True}).eq("id", int(request.form["ask_id"])).execute()
            elif do == "agreement":
                terms = {k: request.form[k] for k in AGREEMENT}
                client.table("flats").update(terms).eq("id", mine[0]["id"]).execute()
            elif do == "expense":
                item = {"flat_id": mine[0]["id"], "paid_by": me,
                        "what": request.form["what"], "amount": float(request.form["amount"])}
                client.table("expenses").insert(item).execute()
            return redirect("/flat")

        flats = client.table("flats").select("*").execute().data
        names, expenses, balances, chat, asks = {}, [], {}, [], []
        if flats:
            ids = [r["user_id"] for r in client.table("flat_members").select("user_id").execute().data]
            people = client.table("profiles").select("id,name").in_("id", ids).execute().data
            known = {p["id"]: p["name"] for p in people}
            names = {i: known.get(i, "Flatmate") for i in ids}
            chat = client.table("flat_messages").select("*").order("id", desc=True).limit(100).execute().data[::-1]
            asks = client.table("money_requests").select("*").order("id", desc=True).limit(50).execute().data
            rows = client.table("expenses").select("*").order("id", desc=True).execute().data
            expenses = [e for e in rows if e["paid_by"] in names]
            share = sum(e["amount"] for e in expenses) / len(ids)
            balances = {i: sum(e["amount"] for e in expenses if e["paid_by"] == i) - share for i in ids}
    except Exception as e:
        return render_template_string(STYLE + TABS, msg=str(e))
    return render_template_string(FLAT, msg="", flat=flats[0] if flats else None, names=names,
                                  expenses=expenses, balances=balances, chat=chat, asks=asks, me=me, agreement=AGREEMENT)


EVENTS = STYLE + TABS + """
<h3>Plans near {{ area }}</h3>
{% for e in events %}<div class="card"><b>{{ e.title }}</b><br>{{ e.day }} {{ e.at_time or '' }} · {{ e.venue }}, {{ e.area }}<br>{{ counts.get(e.id|string, 0) }} going{% if e.spots %} of {{ e.spots }} spots{% endif %}</div>
<form method="post"><input type="hidden" name="event_id" value="{{ e.id }}"><button name="do" value="going">{{ 'Cancel my spot' if e.id in joined else "I'm in" }}</button></form>
{% if e.from_id != me %}<details><summary>Report</summary><form method="post" action="/block"><input type="hidden" name="to_id" value="{{ e.from_id }}"><input type="hidden" name="reason" value="Event {{ e.id }}"><button name="action" value="report">Report and block host</button></form></details>{% else %}<form method="post" action="/remove"><input type="hidden" name="kind" value="events"><button class="outline" name="id" value="{{ e.id }}">Delete</button></form>{% endif %}
{% else %}<p>No plans nearby yet. Start one below!</p>{% endfor %}
<div class="card"><b>Going out?</b> Find tickets on <a href="https://www.district.in/" target="_blank" rel="noopener">District</a> or <a href="https://in.bookmyshow.com/" target="_blank" rel="noopener">BookMyShow</a>, then post a plan.</div>
<h3>Start a plan</h3>
<p>Use public places only.</p>
<form method="post">
<input name="title" placeholder="e.g. Saturday chai" maxlength="100" required>
<input name="venue" placeholder="Public venue" maxlength="100" required>
<input name="area" list="areas" placeholder="Area" maxlength="60" required>
<datalist id="areas">{% for a in areas %}<option value="{{ a }}">{% endfor %}</datalist>
<input name="day" type="date" min="{{ today }}" required>
<input name="at_time" type="time">
<input name="spots" type="number" min="2" max="100" placeholder="Spots (optional)">
<button name="do" value="add">Post plan</button></form>"""


@app.route("/events", methods=["GET", "POST"])
def events():
    if "token" not in session:
        return redirect("/")
    me = session["user_id"]
    try:
        client = db()
        rows = client.table("profiles").select("*").eq("id", me).execute().data
        if not rows:
            return redirect("/profile")
        mine = rows[0]
        if request.method == "POST":
            if request.form["do"] == "add":
                event = {k: request.form[k] for k in ("title", "venue", "area", "day")}
                event.update({"from_id": me, "city": mine["city"]})
                event["at_time"] = request.form["at_time"] or None
                event["spots"] = request.form["spots"] or None
                client.table("events").insert(event).execute()
            else:
                going = {"event_id": int(request.form["event_id"]), "user_id": me}
                if client.table("event_going").select("event_id").eq("event_id", going["event_id"]).execute().data:
                    db().table("event_going").delete().eq("event_id", going["event_id"]).execute()
                else:
                    if not db().rpc("has_room", {"plan": going["event_id"]}).execute().data:
                        return render_template_string(STYLE + TABS, msg="Sorry, that plan is full.")
                    db().table("event_going").insert(going).execute()
            return redirect("/events")

        def nearby(e):
            if not mine["radius"] or e["area"].strip().lower() == mine["area"].strip().lower():
                return True
            km = distance_km(mine["area"], e["area"])
            return km is not None and km <= mine["radius"]

        upcoming = (client.table("events").select("*").eq("city", mine["city"])
                    .gte("day", date.today().isoformat()).order("day").execute().data)
        joined = [r["event_id"] for r in client.table("event_going").select("event_id").execute().data]
        counts = {str(r["event_id"]): r["total"] for r in client.rpc("event_counts", {}).execute().data}
    except Exception as e:
        return render_template_string(STYLE + TABS, msg=str(e))
    return render_template_string(EVENTS, joined=joined, msg="", area=mine["area"], me=me, counts=counts, areas=AREAS,
                                  today=date.today().isoformat(), events=[e for e in upcoming if nearby(e)])


PRIVACY = STYLE + """
<h3>Privacy policy</h3>
<p>Casa is for people aged 18 or older.</p>
<p><b>What we collect:</b> email, profile answers, area, budget, photos, optional home state and religion with your preferences, likes, messages, posts, events, team expenses, money requests and any UPI ID you add, blocks and reports.</p>
<p><b>Why:</b> to match flatmates, run the features you use and keep users safe.</p>
<p><b>Who sees it:</b> logged-in users can see profiles and photos. Gender, home state and religion are used for matching and not shown. The app owner can access stored data. We use Supabase to store data and Render to host the site.</p>
<p><b>Deleting:</b> use Delete account on your profile. Some records, such as reports and team details, may remain.</p>
<p><b>Contact:</b> {{ contact }}</p>"""


@app.route("/privacy")
def privacy():
    return render_template_string(PRIVACY, msg="", contact=CONTACT)


@app.route("/manifest.json")
def manifest():
    icons = [{"src": f"/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any maskable"} for n in (192, 512)]
    return {"name": "Casa", "short_name": "Casa", "start_url": "/", "display": "standalone",
            "background_color": "#f6f3ff", "theme_color": "#6d28ff", "icons": icons}


@app.route("/icon-<any('192', '512'):size>.png")
def icon(size):
    image = Image.new("RGB", (512, 512), "#6d28ff")
    draw = ImageDraw.Draw(image)
    house = [(256, 104), (404, 226), (404, 396), (108, 396), (108, 226), (256, 104)]
    draw.polygon(house, fill="#c6ff3d")
    draw.line(house + [house[1]], fill="#c6ff3d", width=44, joint="curve")
    for x in (200, 312):  # eyes
        draw.rounded_rectangle([x - 18, 236, x + 18, 296], radius=18, fill="#14121f")
    draw.arc([190, 262, 322, 370], start=25, end=155, fill="#14121f", width=22)  # smile
    out = io.BytesIO()
    image.resize((int(size), int(size))).save(out, "PNG")
    return out.getvalue(), {"Content-Type": "image/png"}


FORGOT = STYLE + """
<h3>Reset your password</h3>
<form method="post" class="card">
{% if email %}<p>If <b>{{ email }}</b> has an account, a code is on its way. Check spam too.</p>
<input name="code" inputmode="numeric" maxlength="10" placeholder="Code" required>
<input name="password" type="password" minlength="8" placeholder="New password (8+ characters)" autocomplete="new-password" required>
<button>Set new password</button>
{% else %}<input name="email" type="email" placeholder="Your email" required><button>Email me a code</button>{% endif %}
</form>
<p><a href="/">Back to log in</a> · <a href="/forgot?again=1">Start again</a></p>"""


@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    if "again" in request.args:
        session.pop("reset_email", None)
    email, msg = session.get("reset_email"), ""
    if request.method == "POST":
        try:
            if "email" in request.form:
                email = session["reset_email"] = request.form["email"]
                db().auth.reset_password_for_email(email)
            else:
                client = db()
                check = {"email": email, "token": request.form["code"].strip(), "type": "recovery"}
                result = client.auth.verify_otp(check)
                client.auth.update_user({"password": request.form["password"]})
                session.pop("reset_email", None)
                keep(result)
                session["user_id"] = result.user.id
                return redirect("/profile")
        except Exception as e:
            msg = str(e)
    return render_template_string(FORGOT, msg=msg, email=email)


@app.route("/alerts")
def alerts():
    if "token" not in session:
        return {"n": 0}
    try:
        client, me = db(), session["user_id"]
        matched = len(client.rpc("mutual_matches", {}).execute().data)
        received = client.table("messages").select("id", count="exact").eq("to_id", me).limit(1).execute().count
        due = (client.table("money_requests").select("id", count="exact")
               .eq("to_id", me).eq("paid", False).limit(1).execute().count)
        return {"n": matched + received, "who": me, "due": due}
    except Exception:
        return {"n": 0}


SAVED = STYLE + TABS + """
<h3>My shortlist</h3>
{% if people %}<div class="card" style="overflow-x:auto"><table cellpadding="8">
{% for label, key in [('Name','name'),('Area','area'),('Rent / budget ₹','budget'),('Deposit ₹','deposit'),('Furnishing','furnished'),('Move in','move_in'),('Metro','metro')] %}
<tr><th align="left">{{ label }}</th>{% for p in people %}<td>{{ p[key] if p[key] is not none and p[key] != '' else '–' }}</td>{% endfor %}</tr>{% endfor %}
<tr><th align="left">Habits in common</th>{% for p in people %}<td>{{ p.common }} of 5</td>{% endfor %}</tr></table></div>
{% else %}<p>Nothing saved yet. Tap ☆ on a match.</p>{% endif %}
<p><a href="/matches">Back to Find</a></p>"""


@app.route("/saved")
def saved_list():
    if "token" not in session:
        return redirect("/")
    try:
        client = db()
        ids = [r["to_id"] for r in client.table("shortlist").select("to_id").execute().data]
        rows = client.table("profiles").select("*").execute().data
        me = next((r for r in rows if r["id"] == session["user_id"]), None)
        if me is None:
            return redirect("/profile")
        people = [{**r, "common": sum(r[k] == me[k] for k in QUESTIONS)} for r in rows if r["id"] in ids]
    except Exception as e:
        return render_template_string(STYLE + TABS, msg=str(e))
    return render_template_string(SAVED, msg="", people=people)


@app.post("/save")
def save():
    if "token" not in session:
        return redirect("/")
    row = {"from_id": session["user_id"], "to_id": request.form["to_id"]}
    try:
        table = db().table("shortlist")
        if table.select("to_id").eq("to_id", row["to_id"]).execute().data:
            db().table("shortlist").delete().eq("to_id", row["to_id"]).execute()
        else:
            db().table("shortlist").insert(row).execute()
    except Exception as e:
        return render_template_string(STYLE + TABS, msg=str(e))
    return redirect("/matches")


@app.post("/pause")
def pause():
    if "token" not in session:
        return redirect("/")
    try:
        table = db().table("profiles")
        now = table.select("hidden").eq("id", session["user_id"]).execute().data
        if now:
            db().table("profiles").update({"hidden": not now[0]["hidden"]}).eq("id", session["user_id"]).execute()
    except Exception as e:
        return render_template_string(STYLE + TABS, msg=str(e))
    return redirect("/profile")


@app.post("/feedback")
def feedback():
    if "token" not in session:
        return redirect("/")
    try:
        note = {"from_id": session["user_id"], "body": request.form["body"]}
        db().table("feedback").insert(note, returning="minimal").execute()
    except Exception as e:
        return render_template_string(STYLE + TABS, msg=str(e))
    return render_template_string(STYLE + TABS, msg="Thank you! Your feedback was sent.")


@app.route("/.well-known/assetlinks.json")
def assetlinks():
    # Paste the contents of assetlinks.json into Render as ASSETLINKS
    return os.environ.get("ASSETLINKS", "[]"), {"Content-Type": "application/json"}


@app.route("/sw.js")
def service_worker():
    return "self.addEventListener('fetch', () => {});", {"Content-Type": "text/javascript"}


@app.post("/remove")
def remove():
    kind = request.form["kind"]
    if "token" not in session or kind not in ("posts", "events"):
        return redirect("/")
    try:
        db().table(kind).delete().eq("id", int(request.form["id"])).eq("from_id", session["user_id"]).execute()
    except Exception as e:
        return render_template_string(STYLE + TABS, msg=str(e))
    return redirect("/community" if kind == "posts" else "/events")


@app.route("/delete-account")
def delete_account_help():
    return render_template_string(STYLE + """
<h3>Delete your Casa account</h3>
<p>Log in, open <b>Profile</b>, scroll down, tick <b>Delete my account permanently</b> and tap <b>Delete account</b>.</p>
<p>Can't log in? Email <a href="mailto:{{ contact }}">{{ contact }}</a> from your registered address and ask us to delete your account.</p>
<p>Your account, profile and uploaded profile and room photos are deleted. Reports, feedback and shared-team details may be kept for safety and records.</p>""",
                                  msg="", contact=CONTACT)


@app.route("/child-safety")
def child_safety():
    return render_template_string(STYLE + """
<h3>Casa standards against child sexual abuse and exploitation (CSAE)</h3>
<p>Casa is only for adults aged 18 or older.</p>
<p>Casa strictly prohibits child sexual abuse and exploitation. This includes any child sexual abuse material (CSAM), sexualising a child, grooming, sextortion, trafficking, and using Casa to contact or arrange access to a child for abuse. It covers profiles, photos, chats, posts and plans.</p>
<p><b>Report it:</b> use Report inside Casa, send feedback from your Profile, or email <a href="mailto:{{ contact }}">{{ contact }}</a>. Do not copy, save or forward abusive images.</p>
<p><b>What we do:</b> we review reports, remove violating content, ban the accounts involved, and report child sexual abuse material and related offences to the relevant authorities, as the law requires. We also remove accounts found to belong to under-18s.</p>
<p>In India, you can report at <a href="https://cybercrime.gov.in">cybercrime.gov.in</a>. A child in danger can be reported to Childline on 1098 or emergency services on 112.</p>
<p><b>Child safety contact:</b> <a href="mailto:{{ contact }}">{{ contact }}</a></p>""",
                                  msg="", contact=CONTACT)


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/")


if __name__ == "__main__":
    app.run(debug=True)
