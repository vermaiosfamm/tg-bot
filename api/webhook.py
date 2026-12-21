"""
Telegram Digital Product Selling Bot
Vercel Serverless + Upstash Redis
"""

import os
import json
import time
import re
from io import BytesIO
from html import escape as html_esc
from datetime import datetime, timezone, timedelta

from flask import Flask, request, jsonify
import requests
import qrcode
from upstash_redis import Redis

# ============================================================
#  CONFIG (from Vercel environment variables)
# ============================================================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
BASE_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"

redis = Redis(
    url=os.environ.get("UPSTASH_REDIS_REST_URL", ""),
    token=os.environ.get("UPSTASH_REDIS_REST_TOKEN", ""),
)

IST = timezone(timedelta(hours=5, minutes=30))

app = Flask(__name__)

# ============================================================
#  STORAGE HELPERS (Redis)
# ============================================================
def load(name, default=None):
    try:
        data = redis.get(name)
        if data is None:
            return default
        if isinstance(data, (dict, list)):
            return data
        return json.loads(data)
    except Exception as e:
        print(f"[REDIS LOAD ERR] {name}: {e}")
        return default

def save(name, data):
    try:
        redis.set(name, json.dumps(data, ensure_ascii=False))
    except Exception as e:
        print(f"[REDIS SAVE ERR] {name}: {e}")

DEFAULT_SETTINGS = {
    "admin_pass": "PalakJi",
    "site_name": "Digital Store",
    "announcement": "🔥 Instant delivery after payment verification",
    "watermark": "© Digital Store",
    "upi_id": "yourupi@upi",
    "upi_name": "Digital Store",
    "admins": [],
    "messages": {
        "welcome": "🎉 <b>Welcome to {site_name}!</b>\n\n{announcement}\n\n<i>{watermark}</i>",
        "products_intro": "🛍 <b>Available Products</b>\n\nChoose a product to buy:",
        "ask_email": "📧 Please enter your <b>email address</b>:",
        "qr_caption": "💳 <b>Payment Details</b>\n\n📦 {product}\n💰 <b>₹{amount}</b>\n🆔 <code>{order_id}</code>\n\n📲 <b>UPI:</b> <code>{upi_id}</code>\n\n✅ After paying, tap <b>I Paid</b>",
        "payment_pending": "⏳ <b>Payment not received yet</b>\n\nWe haven't received your payment confirmation. Please wait for admin verification. You'll be notified once confirmed.",
        "invalid_email": "❌ Invalid email. Please try again:",
    }
}

def init_data():
    if load("settings") is None: save("settings", DEFAULT_SETTINGS)
    if load("products") is None: save("products", [])
    if load("users") is None: save("users", {})
    if load("orders") is None: save("orders", [])
    if load("temp") is None: save("temp", {})
    if load("counters") is None: save("counters", {"product_id": 0})

# ============================================================
#  TELEGRAM API WRAPPERS
# ============================================================
def tg(method, **params):
    try:
        r = requests.post(f"{BASE_URL}/{method}", json=params, timeout=30)
        return r.json()
    except Exception as e:
        print(f"[TG ERR] {method}: {e}")
        return {"ok": False, "error": str(e)}

def send_msg(chat_id, text, kb=None, parse_mode="HTML"):
    params = {"chat_id": chat_id, "text": text,
              "parse_mode": parse_mode, "disable_web_page_preview": True}
    if kb: params["reply_markup"] = kb
    return tg("sendMessage", **params)

def edit_msg(chat_id, message_id, text, kb=None, parse_mode="HTML"):
    params = {"chat_id": chat_id, "message_id": message_id, "text": text,
              "parse_mode": parse_mode, "disable_web_page_preview": True}
    if kb: params["reply_markup"] = kb
    return tg("editMessageText", **params)

def send_photo_file(chat_id, buf, caption=None, kb=None, parse_mode="HTML"):
    data = {"chat_id": chat_id, "parse_mode": parse_mode}
    if caption: data["caption"] = caption
    if kb: data["reply_markup"] = json.dumps(kb)
    files = {"photo": ("qr.png", buf, "image/png")}
    try:
        r = requests.post(f"{BASE_URL}/sendPhoto", data=data, files=files, timeout=60)
        return r.json()
    except Exception as e:
        return {"ok": False, "error": str(e)}

def answer_cb(cb_id, text=None):
    params = {"callback_query_id": cb_id}
    if text: params["text"] = text
    return tg("answerCallbackQuery", **params)

# ============================================================
#  UTILITIES
# ============================================================
def make_kb(rows): return {"inline_keyboard": rows}

def btn(text, callback_data=None, url=None):
    if url: return {"text": text, "url": url}
    return {"text": text, "callback_data": callback_data}

def get_settings():  return load("settings", DEFAULT_SETTINGS)
def get_users():     return load("users", {})
def get_products():  return load("products", [])
def get_orders():    return load("orders", [])
def get_temp():      return load("temp", {})
def save_temp(t):    save("temp", t)

def is_admin_uid(uid):
    return str(uid) in [str(a) for a in get_settings().get("admins", [])]

def is_admin_authed(uid):
    t = get_temp().get(str(uid), {})
    authed_at = t.get("admin_authed_at", 0)
    # Session valid for 24 hours
    return bool(t.get("admin_authed") and (time.time() - authed_at < 86400))

def set_admin_authed(uid, val=True):
    t = get_temp()
    u = t.setdefault(str(uid), {})
    u["admin_authed"] = val
    if val: u["admin_authed_at"] = int(time.time())
    save_temp(t)

def get_flow(uid):
    u = get_temp().get(str(uid), {})
    return u.get("flow"), u.get("flow_data", {})

def set_flow(uid, flow, data=None):
    t = get_temp()
    u = t.setdefault(str(uid), {})
    u["flow"] = flow
    u["flow_data"] = data or {}
    save_temp(t)

def clear_flow(uid):
    t = get_temp()
    if str(uid) in t:
        t[str(uid)].pop("flow", None)
        t[str(uid)].pop("flow_data", None)
        save_temp(t)

def is_banned(uid):
    u = get_users().get(str(uid))
    return bool(u and u.get("banned"))

def ensure_user(user_obj):
    users = get_users()
    uid = str(user_obj["id"])
    is_new = False
    if uid not in users:
        users[uid] = {
            "id": user_obj["id"],
            "first_name": user_obj.get("first_name", ""),
            "last_name": user_obj.get("last_name", ""),
            "username": user_obj.get("username", ""),
            "banned": False,
            "created_at": int(time.time()),
        }
        save("users", users)
        is_new = True
    else:
        users[uid]["first_name"] = user_obj.get("first_name", users[uid].get("first_name", ""))
        users[uid]["last_name"] = user_obj.get("last_name", users[uid].get("last_name", ""))
        users[uid]["username"] = user_obj.get("username", users[uid].get("username", ""))
        save("users", users)
    return users[uid], is_new

def make_qr(upi_id, upi_name, amount, note):
    link = f"upi://pay?pa={upi_id}&pn={upi_name}&am={amount}&cu=INR&tn={note}"
    img = qrcode.make(link)
    buf = BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf

def fmt_amount(a):
    try: return f"{float(a):,.2f}"
    except Exception: return str(a)

def is_valid_email(email):
    return bool(re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", email or ""))

def user_link(u):
    uid = u.get("id", "")
    name = html_esc(u.get("first_name", "User"))
    return f'<a href="tg://user?id={uid}">{name}</a>'

def fmt_time(ts=None):
    dt = datetime.fromtimestamp(ts, IST) if ts else datetime.now(IST)
    return dt.strftime("%d %b %Y, %I:%M %p IST")

# ============================================================
#  USER SIDE
# ============================================================
def handle_start(uid):
    settings = get_settings()
    msgs = settings["messages"]
    text = msgs["welcome"].format(
        site_name=settings["site_name"],
        announcement=settings["announcement"],
        watermark=settings["watermark"],
    )
    kb = make_kb([[btn("🛒 Purchase Stuffs", "show_products")]])
    send_msg(uid, text, kb=kb)

def show_products_menu(uid, message_id=None, cb_id=None):
    products = [p for p in get_products() if p.get("active", True)]
    settings = get_settings()
    if not products:
        text = "😔 No products available right now."
        kb = make_kb([[btn("⬅ Back", "back_to_start")]])
    else:
        lines = [settings["messages"]["products_intro"], ""]
        for i, p in enumerate(products, 1):
            lines.append(f"<b>{i}. {html_esc(p['name'])}</b>")
            lines.append(f"💰 ₹{fmt_amount(p['price'])}")
            lines.append(f"📝 {html_esc(p.get('description', ''))}")
            lines.append("")
        text = "\n".join(lines).strip()
        rows = []
        row = []
        for i, p in enumerate(products, 1):
            row.append(btn(f"🛒 {i}", f"buy_{p['id']}"))
            if len(row) == 3:
                rows.append(row); row = []
        if row: rows.append(row)
        rows.append([btn("⬅ Back", "back_to_start")])
        kb = make_kb(rows)

    if cb_id: answer_cb(cb_id)
    if message_id: edit_msg(uid, message_id, text, kb=kb)
    else: send_msg(uid, text, kb=kb)

def handle_buy_click(uid, product_id, cb_id):
    product = next((p for p in get_products() if str(p["id"]) == str(product_id)), None)
    if not product:
        answer_cb(cb_id, "Product not found")
        return
    answer_cb(cb_id)
    set_flow(uid, "ask_email", {"product_id": product["id"]})
    send_msg(uid, get_settings()["messages"]["ask_email"])

def handle_email_input(uid, text):
    settings = get_settings()
    if not is_valid_email(text):
        send_msg(uid, settings["messages"]["invalid_email"])
        return
    flow, data = get_flow(uid)
    product = next((p for p in get_products() if str(p["id"]) == str(data.get("product_id"))), None)
    if not product:
        clear_flow(uid)
        send_msg(uid, "❌ Product not found. Send /start to shop again.")
        return

    order_id = f"ORD{int(time.time())}{uid}"
    order = {
        "order_id": order_id,
        "user_id": uid,
        "email": text.strip(),
        "product_id": product["id"],
        "product_name": product["name"],
        "amount": product["price"],
        "status": "awaiting_payment",
        "paid_clicked": False,
        "created_at": int(time.time()),
    }
    orders = get_orders()
    orders.append(order)
    save("orders", orders)
    clear_flow(uid)

    try:
        qr_buf = make_qr(settings["upi_id"], settings["upi_name"], product["price"], order_id)
    except Exception as e:
        send_msg(uid, f"❌ QR generation failed: {e}")
        return

    caption = settings["messages"]["qr_caption"].format(
        product=html_esc(product["name"]),
        amount=fmt_amount(product["price"]),
        order_id=order_id,
        upi_id=html_esc(settings["upi_id"]),
    )
    kb = make_kb([
        [btn("✅ I Paid", f"paid_{order_id}")],
        [btn("❌ Cancel", f"cancel_{order_id}")],
    ])
    send_photo_file(uid, qr_buf, caption=caption, kb=kb)

def handle_i_paid(uid, order_id, cb_id, user):
    orders = get_orders()
    order = next((o for o in orders if o["order_id"] == order_id), None)
    if not order:
        answer_cb(cb_id, "Order not found")
        return
    if order.get("paid_clicked"):
        answer_cb(cb_id, "⚠️ Already notified admin")
        return
    order["paid_clicked"] = True
    order["status"] = "paid"
    save("orders", orders)
    answer_cb(cb_id, "✅ Sent to admin")
    send_msg(uid, get_settings()["messages"]["payment_pending"])
    notify_admins_new_paid_order(order, user)

def notify_admins_new_paid_order(order, user):
    settings = get_settings()
    admins = settings.get("admins", [])
    if not admins: return
    uid = user["id"]
    username = user.get("username", "")
    username_text = f"@{username}" if username else "—"
    text = (
        f"💰 <b>New Paid Order</b>\n\n"
        f"🆔 <b>Order:</b> <code>{order['order_id']}</code>\n"
        f"📦 <b>Product:</b> {html_esc(order['product_name'])}\n"
        f"💵 <b>Amount:</b> ₹{fmt_amount(order['amount'])}\n"
        f"📧 <b>Email:</b> <code>{html_esc(order['email'])}</code>\n\n"
        f"👤 <b>User:</b> {user_link(user)}\n"
        f"🆔 <b>User ID:</b> <code>{uid}</code>\n"
        f"🔗 <b>Username:</b> {username_text}\n"
        f"🔗 <b>Link:</b> <a href=\"tg://user?id={uid}\">Open Chat</a>\n\n"
        f"🕐 <b>Time:</b> {fmt_time(order['created_at'])}"
    )
    kb = make_kb([[
        btn("✅ Mark Verified", f"order_verify_{order['order_id']}"),
        btn("❌ Reject", f"order_reject_{order['order_id']}"),
    ]])
    for admin_id in admins:
        send_msg(admin_id, text, kb=kb)

def notify_admins_new_user(user):
    settings = get_settings()
    admins = settings.get("admins", [])
    if not admins: return
    uid = user["id"]
    username = user.get("username", "")
    username_text = f"@{username}" if username else "—"
    text = (
        f"🆕 <b>New User Joined</b>\n\n"
        f"👤 <b>Name:</b> {user_link(user)}\n"
        f"🆔 <b>User ID:</b> <code>{uid}</code>\n"
        f"🔗 <b>Username:</b> {username_text}\n"
        f"📅 <b>Time:</b> {fmt_time()}\n\n"
        f"<a href=\"tg://user?id={uid}\">Open Chat</a>"
    )
    for admin_id in admins:
        send_msg(admin_id, text)

# ============================================================
#  ADMIN SIDE
# ============================================================
def handle_admin_command(uid):
    if is_admin_authed(uid):
        show_admin_menu(uid)
    else:
        set_flow(uid, "admin_login")
        send_msg(uid, "🔐 <b>Admin Login</b>\n\nPlease enter the admin password:")

def handle_admin_login(uid, text):
    settings = get_settings()
    if text.strip() != settings["admin_pass"]:
        send_msg(uid, "❌ Invalid password. Try again:")
        return
    admins = settings.get("admins", [])
    if not admins:
        settings["admins"] = [uid]
        save("settings", settings)
        set_admin_authed(uid, True)
        clear_flow(uid)
        send_msg(uid, f"✅ <b>Login successful!</b>\n\nYou are the first admin.\nYour ID: <code>{uid}</code>")
    elif str(uid) in [str(a) for a in admins]:
        set_admin_authed(uid, True)
        clear_flow(uid)
        send_msg(uid, "✅ <b>Login successful!</b>")
    else:
        clear_flow(uid)
        send_msg(uid, "❌ You are not authorized as admin.")
        return
    show_admin_menu(uid)

def show_admin_menu(uid, message_id=None):
    text = "🛠 <b>Admin Panel</b>\n\nChoose an option:"
    kb = make_kb([
        [btn("📊 Stats", "adm_stats"), btn("👥 Users", "adm_users_0")],
        [btn("📦 Products", "adm_products"), btn("🚫 Ban/Unban", "adm_ban_menu")],
        [btn("✏️ Edit Messages", "adm_messages"), btn("📢 Broadcast", "adm_broadcast")],
        [btn("🛡️ Admins", "adm_admins"), btn("💳 UPI", "adm_upi")],
        [btn("🚪 Logout", "adm_logout")],
    ])
    if message_id: edit_msg(uid, message_id, text, kb=kb)
    else: send_msg(uid, text, kb=kb)

def show_stats(uid, message_id, cb_id):
    users = get_users(); orders = get_orders(); products = get_products()
    revenue = sum(o["amount"] for o in orders if o.get("status") == "verified")
    paid = len([o for o in orders if o.get("status") == "paid"])
    awaiting = len([o for o in orders if o.get("status") == "awaiting_payment"])
    verified = len([o for o in orders if o.get("status") == "verified"])
    rejected = len([o for o in orders if o.get("status") == "rejected"])
    banned = len([u for u in users.values() if u.get("banned")])
    text = (
        "📊 <b>Statistics</b>\n\n"
        f"👥 Total Users: <b>{len(users)}</b>\n"
        f"🚫 Banned: <b>{banned}</b>\n\n"
        f"📦 Products: <b>{len(products)}</b>\n\n"
        f"🛒 Total Orders: <b>{len(orders)}</b>\n"
        f"⏳ Awaiting: <b>{awaiting}</b>\n"
        f"💰 Paid: <b>{paid}</b>\n"
        f"✅ Verified: <b>{verified}</b>\n"
        f"❌ Rejected: <b>{rejected}</b>\n"
        f"💵 Revenue: <b>₹{fmt_amount(revenue)}</b>"
    )
    kb = make_kb([[btn("⬅ Back", "adm_back")]])
    answer_cb(cb_id)
    edit_msg(uid, message_id, text, kb=kb)

def show_users_page(uid, message_id, cb_id, page=0):
    users = get_users()
    ulist = list(users.values())
    ulist.sort(key=lambda u: u.get("created_at", 0), reverse=True)
    per_page = 8
    total_pages = max(1, (len(ulist) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    page_users = ulist[page*per_page:(page+1)*per_page]
    rows = []
    for u in page_users:
        name = u.get("first_name", "User")
        uname = f"@{u['username']}" if u.get("username") else ""
        flag = " 🚫" if u.get("banned") else ""
        rows.append([btn(f"👤 {name} {uname}{flag}".strip()[:60], f"adm_user_{u['id']}")])
    nav = []
    if page > 0: nav.append(btn("⬅ Prev", f"adm_users_{page-1}"))
    if page < total_pages - 1: nav.append(btn("Next ➡", f"adm_users_{page+1}"))
    if nav: rows.append(nav)
    rows.append([btn("⬅ Back", "adm_back")])
    text = f"👥 <b>Users List</b> (Page {page+1}/{total_pages})\n\nTotal: <b>{len(users)}</b>"
    answer_cb(cb_id)
    edit_msg(uid, message_id, text, kb=make_kb(rows))

def show_user_detail(uid, message_id, cb_id, target):
    users = get_users()
    u = users.get(str(target))
    if not u:
        answer_cb(cb_id, "User not found"); return
    orders = [o for o in get_orders() if str(o["user_id"]) == str(target)]
    text = (
        f"👤 <b>User Details</b>\n\n"
        f"🆔 <b>ID:</b> <code>{u['id']}</code>\n"
        f"📝 <b>Name:</b> {html_esc(u.get('first_name', ''))} {html_esc(u.get('last_name', ''))}\n"
        f"🔗 <b>Username:</b> @{u.get('username', '—')}\n"
        f"🚫 <b>Banned:</b> {'Yes' if u.get('banned') else 'No'}\n"
        f"📅 <b>Joined:</b> {fmt_time(u.get('created_at', 0))}\n\n"
        f"🛒 <b>Orders:</b> {len(orders)}"
    )
    ban_text = "✅ Unban User" if u.get("banned") else "🚫 Ban User"
    ban_act = f"adm_unban_{u['id']}" if u.get("banned") else f"adm_ban_{u['id']}"
    kb = make_kb([
        [btn(ban_text, ban_act)],
        [btn("⬅ Back to Users", "adm_users_0")],
    ])
    answer_cb(cb_id)
    edit_msg(uid, message_id, text, kb=kb)

def handle_ban_unban(uid, message_id, cb_id, target, ban):
    users = get_users()
    u = users.get(str(target))
    if not u:
        answer_cb(cb_id, "User not found"); return
    u["banned"] = ban
    save("users", users)
    answer_cb(cb_id, "🚫 Banned" if ban else "✅ Unbanned")
    show_user_detail(uid, message_id, None, target)
    try:
        if ban: send_msg(int(target), "🚫 You have been banned from using this bot.")
        else: send_msg(int(target), "✅ You have been unbanned.")
    except Exception:
        pass

def show_products_admin(uid, message_id, cb_id):
    products = get_products()
    rows = []
    for p in products:
        flag = "✅" if p.get("active", True) else "🚫"
        rows.append([btn(f"{flag} #{p['id']} - {p['name'][:30]}", f"adm_prod_{p['id']}")])
    rows.append([btn("➕ Add Product", "adm_prod_add")])
    rows.append([btn("⬅ Back", "adm_back")])
    text = f"📦 <b>Products</b>\n\nTotal: <b>{len(products)}</b>"
    answer_cb(cb_id)
    edit_msg(uid, message_id, text, kb=make_kb(rows))

def show_product_detail_admin(uid, message_id, cb_id, pid):
    product = next((p for p in get_products() if str(p["id"]) == str(pid)), None)
    if not product:
        answer_cb(cb_id, "Not found"); return
    flag = "✅ Active" if product.get("active", True) else "🚫 Hidden"
    text = (
        f"📦 <b>Product Details</b>\n\n"
        f"🆔 <b>ID:</b> {product['id']}\n"
        f"📛 <b>Name:</b> {html_esc(product['name'])}\n"
        f"💰 <b>Price:</b> ₹{fmt_amount(product['price'])}\n"
        f"📝 <b>Description:</b> {html_esc(product.get('description', ''))}\n"
        f"🔘 <b>Status:</b> {flag}\n"
        f"🖼 <b>Image:</b> {'Yes' if product.get('image') else 'No'}"
    )
    kb = make_kb([
        [btn("✏️ Name", f"adm_prod_edit_name_{product['id']}"),
         btn("✏️ Desc", f"adm_prod_edit_desc_{product['id']}")],
        [btn("✏️ Price", f"adm_prod_edit_price_{product['id']}"),
         btn("✏️ Image", f"adm_prod_edit_image_{product['id']}")],
        [btn("🔄 Toggle Active", f"adm_prod_toggle_{product['id']}"),
         btn("🗑 Delete", f"adm_prod_del_{product['id']}")],
        [btn("⬅ Back to Products", "adm_products")],
    ])
    answer_cb(cb_id)
    edit_msg(uid, message_id, text, kb=kb)

def start_add_product(uid):
    set_flow(uid, "adm_add_prod_name")
    send_msg(uid, "➕ <b>Add Product</b>\n\nStep 1/4: Send the product <b>name</b>:")

def handle_add_product(uid, text, msg=None):
    flow, data = get_flow(uid)
    if flow == "adm_add_prod_name":
        data["name"] = text.strip()
        set_flow(uid, "adm_add_prod_desc", data)
        send_msg(uid, "Step 2/4: Send the <b>description</b>:")
    elif flow == "adm_add_prod_desc":
        data["description"] = text.strip()
        set_flow(uid, "adm_add_prod_price", data)
        send_msg(uid, "Step 3/4: Send the <b>price</b> (numbers only):")
    elif flow == "adm_add_prod_price":
        try: price = float(re.sub(r"[^0-9.]", "", text))
        except Exception:
            send_msg(uid, "❌ Invalid price. Try again:"); return
        data["price"] = price
        set_flow(uid, "adm_add_prod_image", data)
        send_msg(uid, "Step 4/4: Send <b>image</b> (photo / URL) or /skip:")
    elif flow == "adm_add_prod_image":
        if msg and "photo" in msg:
            data["image"] = msg["photo"][-1]["file_id"]
        elif text.strip() == "/skip":
            data["image"] = None
        elif text.strip():
            data["image"] = text.strip()
        else:
            send_msg(uid, "❌ Send photo, URL, or /skip:"); return
        counters = load("counters", {"product_id": 0})
        counters["product_id"] += 1
        save("counters", counters)
        products = get_products()
        products.append({
            "id": counters["product_id"],
            "name": data["name"],
            "description": data["description"],
            "price": data["price"],
            "image": data.get("image"),
            "active": True,
        })
        save("products", products)
        clear_flow(uid)
        send_msg(uid, f"✅ Product added!\n\n📛 {html_esc(data['name'])}\n💰 ₹{fmt_amount(data['price'])}")

def handle_edit_product_flow(uid, text, flow, data):
    products = get_products()
    pid = str(data.get("id"))
    if flow == "adm_edit_prod_name":
        for p in products:
            if str(p["id"]) == pid: p["name"] = text.strip(); break
        save("products", products); clear_flow(uid); send_msg(uid, "✅ Name updated!")
    elif flow == "adm_edit_prod_desc":
        for p in products:
            if str(p["id"]) == pid: p["description"] = text.strip(); break
        save("products", products); clear_flow(uid); send_msg(uid, "✅ Description updated!")
    elif flow == "adm_edit_prod_price":
        try: price = float(re.sub(r"[^0-9.]", "", text))
        except Exception:
            send_msg(uid, "❌ Invalid price. Try again:"); return
        for p in products:
            if str(p["id"]) == pid: p["price"] = price; break
        save("products", products); clear_flow(uid); send_msg(uid, "✅ Price updated!")
    elif flow == "adm_edit_prod_image":
        val = None if text.strip() == "/skip" else text.strip()
        for p in products:
            if str(p["id"]) == pid: p["image"] = val; break
        save("products", products); clear_flow(uid); send_msg(uid, "✅ Image updated!")

def show_messages_menu(uid, message_id, cb_id):
    labels = {
        "welcome": "Welcome Message",
        "products_intro": "Products Intro",
        "ask_email": "Ask Email",
        "qr_caption": "QR Caption",
        "payment_pending": "Payment Pending",
        "invalid_email": "Invalid Email",
    }
    rows = [[btn(f"✏️ {v}", f"adm_edit_msg_{k}")] for k, v in labels.items()]
    rows.append([btn("⬅ Back", "adm_back")])
    answer_cb(cb_id)
    edit_msg(uid, message_id,
             "✏️ <b>Edit Messages</b>\n\nChoose a message to edit.\nHTML supported.",
             kb=make_kb(rows))

def handle_edit_message_flow(uid, text, flow):
    key = flow.replace("adm_edit_msg_", "")
    settings = get_settings()
    settings["messages"][key] = text
    save("settings", settings)
    clear_flow(uid)
    send_msg(uid, f"✅ Message '<b>{key}</b>' updated!")

def show_ban_menu(uid, message_id, cb_id):
    set_flow(uid, "adm_ban_lookup")
    answer_cb(cb_id)
    edit_msg(uid, message_id,
             "🚫 <b>Ban / Unban User</b>\n\nSend the <b>user ID</b>:",
             kb=make_kb([[btn("⬅ Back", "adm_back")]]))

def handle_ban_lookup(uid, text):
    try: target = int(text.strip())
    except Exception:
        send_msg(uid, "❌ Invalid ID. Try again:"); return
    u = get_users().get(str(target))
    if not u:
        send_msg(uid, "❌ User not found. Try again:"); return
    clear_flow(uid)
    banned = u.get("banned", False)
    ban_text = "✅ Unban" if banned else "🚫 Ban"
    ban_act = f"adm_unban_{u['id']}" if banned else f"adm_ban_{u['id']}"
    txt = (
        f"👤 <b>User Found</b>\n\n"
        f"🆔 <code>{u['id']}</code>\n"
        f"📝 {html_esc(u.get('first_name', ''))} {html_esc(u.get('last_name', ''))}\n"
        f"🔗 @{u.get('username', '—')}\n"
        f"🚫 Banned: {'Yes' if banned else 'No'}"
    )
    send_msg(uid, txt, kb=make_kb([[btn(ban_text, ban_act)], [btn("⬅ Back", "adm_back")]]))

def show_admins_menu(uid, message_id, cb_id):
    settings = get_settings()
    admins = settings.get("admins", [])
    lst = "\n".join([f"• <code>{a}</code>" for a in admins]) or "—"
    text = f"🛡 <b>Admins</b>\n\nTotal: <b>{len(admins)}</b>\n\n{lst}"
    kb = make_kb([
        [btn("➕ Add Admin", "adm_add_admin")],
        [btn("🗑 Remove Admin", "adm_rem_admin")],
        [btn("⬅ Back", "adm_back")],
    ])
    answer_cb(cb_id)
    edit_msg(uid, message_id, text, kb=kb)

def show_upi_menu(uid, message_id, cb_id):
    s = get_settings()
    text = f"💳 <b>UPI Settings</b>\n\nUPI ID: <code>{html_esc(s['upi_id'])}</code>\nName: <b>{html_esc(s['upi_name'])}</b>"
    kb = make_kb([
        [btn("✏️ Edit UPI ID", "adm_edit_upi_id")],
        [btn("✏️ Edit UPI Name", "adm_edit_upi_name")],
        [btn("⬅ Back", "adm_back")],
    ])
    answer_cb(cb_id)
    edit_msg(uid, message_id, text, kb=kb)

def handle_edit_upi_flow(uid, text, flow):
    s = get_settings()
    if flow == "adm_edit_upi_id":
        s["upi_id"] = text.strip(); save("settings", s); clear_flow(uid)
        send_msg(uid, f"✅ UPI ID updated:\n<code>{html_esc(s['upi_id'])}</code>")
    elif flow == "adm_edit_upi_name":
        s["upi_name"] = text.strip(); save("settings", s); clear_flow(uid)
        send_msg(uid, f"✅ UPI Name updated:\n<b>{html_esc(s['upi_name'])}</b>")

def start_broadcast(uid):
    set_flow(uid, "adm_broadcast_content")
    send_msg(uid, "📢 <b>Broadcast</b>\n\nSend the content to broadcast (text, photo, video, document, etc.).\nHTML supported.")

def handle_broadcast_content(uid, msg, flow, data):
    if flow == "adm_broadcast_content":
        bc = {}
        if "photo" in msg:
            bc = {"type": "photo", "photo": msg["photo"], "caption": msg.get("caption", "")}
        elif "video" in msg:
            bc = {"type": "video", "video": msg["video"], "caption": msg.get("caption", "")}
        elif "document" in msg:
            bc = {"type": "document", "document": msg["document"], "caption": msg.get("caption", "")}
        elif "animation" in msg:
            bc = {"type": "animation", "animation": msg["animation"], "caption": msg.get("caption", "")}
        elif "audio" in msg:
            bc = {"type": "audio", "audio": msg["audio"], "caption": msg.get("caption", "")}
        elif "voice" in msg:
            bc = {"type": "voice", "voice": msg["voice"]}
        elif "sticker" in msg:
            bc = {"type": "sticker", "sticker": msg["sticker"]}
        elif "text" in msg:
            bc = {"type": "text", "text": msg["text"]}
        else:
            send_msg(uid, "❌ Unsupported content. Try again:"); return
        data["msg"] = bc
        set_flow(uid, "adm_broadcast_button_text", data)
        send_msg(uid, "✅ Content saved.\n\nNow send <b>inline button text</b> or /skip for none:")
    elif flow == "adm_broadcast_button_text":
        if msg.get("text", "").strip() == "/skip":
            data["button"] = None
            do_broadcast(uid, data)
        else:
            data["button"] = {"text": msg["text"].strip()}
            set_flow(uid, "adm_broadcast_button_url", data)
            send_msg(uid, "Now send the <b>button URL</b>:")
    elif flow == "adm_broadcast_button_url":
        data["button"]["url"] = msg["text"].strip()
        do_broadcast(uid, data)

def do_broadcast(uid, data):
    users = get_users()
    target_ids = [int(u["id"]) for u in users.values() if not u.get("banned")]
    bc = data["msg"]
    button = data.get("button")
    kb = make_kb([[btn(button["text"], url=button["url"])]]) if button else None
    clear_flow(uid)
    send_msg(uid, f"📢 Broadcasting to <b>{len(target_ids)}</b> users...")
    ok = 0; fail = 0
    for target in target_ids:
        try:
            t = bc["type"]
            if t == "text":
                params = {"chat_id": target, "text": bc["text"], "parse_mode": "HTML"}
                if kb: params["reply_markup"] = kb
                r = tg("sendMessage", **params)
            else:
                if t == "photo":
                    media_id = bc["photo"][-1]["file_id"]
                else:
                    media_id = bc[t]["file_id"]
                params = {"chat_id": target, t: media_id}
                if bc.get("caption"):
                    params["caption"] = bc["caption"]; params["parse_mode"] = "HTML"
                if kb: params["reply_markup"] = kb
                r = tg(f"send{t.capitalize()}", **params)
            if r.get("ok"): ok += 1
            else: fail += 1
            time.sleep(0.05)
        except Exception:
            fail += 1
    send_msg(uid, f"✅ Broadcast complete!\n\n✔️ Success: <b>{ok}</b>\n❌ Failed: <b>{fail}</b>")

def handle_order_verify_start(uid, message_id, cb_id, order_id):
    order = next((o for o in get_orders() if o["order_id"] == order_id), None)
    if not order:
        answer_cb(cb_id, "Order not found"); return
    answer_cb(cb_id, "📤 Send delivery content")
    set_flow(uid, "adm_deliver", {"order_id": order_id})
    send_msg(uid,
        f"✅ <b>Verify & Deliver</b>\n\n"
        f"Order: <code>{order_id}</code>\n"
        f"User: {order['email']}\n\n"
        f"📤 Send the <b>delivery content</b> now (text / photo / video / document / link).\n"
        f"It will be forwarded to the user.\n\n"
        f"Send /cancel to abort.")

def handle_delivery_content(uid, msg):
    flow, data = get_flow(uid)
    order_id = data.get("order_id")
    order = next((o for o in get_orders() if o["order_id"] == order_id), None)
    if not order:
        clear_flow(uid); send_msg(uid, "❌ Order not found."); return
    user_id = order["user_id"]
    try:
        r = tg("copyMessage",
               chat_id=user_id,
               from_chat_id=msg["chat"]["id"],
               message_id=msg["message_id"])
        if not r.get("ok"):
            send_msg(uid, f"❌ Failed to send: {r}"); return
    except Exception as e:
        send_msg(uid, f"❌ Failed: {e}"); return

    orders = get_orders()
    for i, o in enumerate(orders):
        if o["order_id"] == order_id:
            orders[i]["status"] = "verified"
            orders[i]["verified_at"] = int(time.time())
            break
    save("orders", orders)
    send_msg(user_id, "✅ <b>Payment Confirmed!</b>\n\nYour payment has been verified. Delivery details are above.")
    clear_flow(uid)
    send_msg(uid, f"✅ Order <code>{order_id}</code> verified & delivered to user.")

def handle_order_reject(uid, message_id, cb_id, order_id):
    orders = get_orders()
    order = next((o for o in orders if o["order_id"] == order_id), None)
    if not order:
        answer_cb(cb_id, "Order not found"); return
    for i, o in enumerate(orders):
        if o["order_id"] == order_id:
            orders[i]["status"] = "rejected"
            orders[i]["verified_at"] = int(time.time())
            break
    save("orders", orders)
    answer_cb(cb_id, "❌ Rejected")
    try: send_msg(order["user_id"], "❌ <b>Payment Rejected</b>\n\nYour payment could not be verified. Please contact support.")
    except Exception: pass
    if message_id:
        edit_msg(uid, message_id, f"❌ Order <code>{order_id}</code> rejected.")

# ============================================================
#  CALLBACK ROUTER
# ============================================================
def handle_callback(cb):
    cb_id = cb["id"]
    user = cb["from"]
    uid = user["id"]
    data = cb.get("data", "")
    msg = cb.get("message", {})
    message_id = msg.get("message_id")

    _, is_new = ensure_user(user)
    if is_new: notify_admins_new_user(user)

    if is_banned(uid) and not is_admin_uid(uid):
        answer_cb(cb_id, "🚫 You are banned"); return

    # Order actions (admin only) — check before admin_authed gate
    if data.startswith("order_verify_"):
        if not (is_admin_uid(uid) or is_admin_authed(uid)):
            answer_cb(cb_id, "🔒 Admin only"); return
        handle_order_verify_start(uid, message_id, cb_id, data.replace("order_verify_", "")); return
    if data.startswith("order_reject_"):
        if not (is_admin_uid(uid) or is_admin_authed(uid)):
            answer_cb(cb_id, "🔒 Admin only"); return
        handle_order_reject(uid, message_id, cb_id, data.replace("order_reject_", "")); return

    # User callbacks
    if data == "show_products": show_products_menu(uid, message_id, cb_id); return
    if data == "back_to_start":
        answer_cb(cb_id)
        s = get_settings(); m = s["messages"]
        text = m["welcome"].format(site_name=s["site_name"], announcement=s["announcement"], watermark=s["watermark"])
        kb = make_kb([[btn("🛒 Purchase Stuffs", "show_products")]])
        edit_msg(uid, message_id, text, kb=kb); return
    if data.startswith("buy_"):
        handle_buy_click(uid, data.split("_", 1)[1], cb_id); return
    if data.startswith("paid_"):
        handle_i_paid(uid, data.split("_", 1)[1], cb_id, user); return
    if data.startswith("cancel_"):
        oid = data.split("_", 1)[1]
        orders = [o for o in get_orders() if o["order_id"] != oid]
        save("orders", orders)
        answer_cb(cb_id, "❌ Cancelled")
        edit_msg(uid, message_id, "❌ Order cancelled. Send /start to shop again.")
        return

    # Admin gate
    if not is_admin_authed(uid):
        answer_cb(cb_id, "🔒 Admin login required"); return

    if data == "adm_back": answer_cb(cb_id); show_admin_menu(uid, message_id); return
    if data == "adm_stats": show_stats(uid, message_id, cb_id); return
    if data.startswith("adm_users_"):
        show_users_page(uid, message_id, cb_id, int(data.split("_")[-1])); return
    if data.startswith("adm_user_"):
        show_user_detail(uid, message_id, cb_id, data.split("_", 2)[2]); return
    if data == "adm_ban_menu": show_ban_menu(uid, message_id, cb_id); return
    if data.startswith("adm_ban_"):
        handle_ban_unban(uid, message_id, cb_id, data.split("_", 2)[2], True); return
    if data.startswith("adm_unban_"):
        handle_ban_unban(uid, message_id, cb_id, data.split("_", 2)[2], False); return
    if data == "adm_products": show_products_admin(uid, message_id, cb_id); return
    if data == "adm_prod_add": answer_cb(cb_id); start_add_product(uid); return
    if data.startswith("adm_prod_toggle_"):
        pid = data.split("_")[-1]
        products = get_products()
        for p in products:
            if str(p["id"]) == str(pid): p["active"] = not p.get("active", True); break
        save("products", products); answer_cb(cb_id, "✅ Toggled")
        show_product_detail_admin(uid, message_id, None, pid); return
    if data.startswith("adm_prod_del_"):
        pid = data.split("_")[-1]
        save("products", [p for p in get_products() if str(p["id"]) != str(pid)])
        answer_cb(cb_id, "🗑 Deleted")
        show_products_admin(uid, message_id, None); return
    if data.startswith("adm_prod_edit_name_"):
        pid = data.split("_")[-1]; set_flow(uid, "adm_edit_prod_name", {"id": pid})
        answer_cb(cb_id); send_msg(uid, f"📝 Send new <b>name</b> for product #{pid}:"); return
    if data.startswith("adm_prod_edit_desc_"):
        pid = data.split("_")[-1]; set_flow(uid, "adm_edit_prod_desc", {"id": pid})
        answer_cb(cb_id); send_msg(uid, f"📝 Send new <b>description</b> for #{pid}:"); return
    if data.startswith("adm_prod_edit_price_"):
        pid = data.split("_")[-1]; set_flow(uid, "adm_edit_prod_price", {"id": pid})
        answer_cb(cb_id); send_msg(uid, f"💰 Send new <b>price</b> for #{pid}:"); return
    if data.startswith("adm_prod_edit_image_"):
        pid = data.split("_")[-1]; set_flow(uid, "adm_edit_prod_image", {"id": pid})
        answer_cb(cb_id); send_msg(uid, f"🖼 Send new <b>image</b> (URL or /skip) for #{pid}:"); return
    if data.startswith("adm_prod_"):
        show_product_detail_admin(uid, message_id, cb_id, data.split("_", 2)[2]); return
    if data == "adm_messages": show_messages_menu(uid, message_id, cb_id); return
    if data.startswith("adm_edit_msg_"):
        key = data.replace("adm_edit_msg_", "")
        set_flow(uid, f"adm_edit_msg_{key}"); answer_cb(cb_id)
        send_msg(uid, f"✏️ Send new text for <b>{key}</b>:\n\n(HTML supported)"); return
    if data == "adm_broadcast": answer_cb(cb_id); start_broadcast(uid); return
    if data == "adm_admins": show_admins_menu(uid, message_id, cb_id); return
    if data == "adm_add_admin":
        set_flow(uid, "adm_add_admin_id"); answer_cb(cb_id)
        send_msg(uid, "🆔 Send <b>User ID</b> to add as admin:"); return
    if data == "adm_rem_admin":
        set_flow(uid, "adm_rem_admin_id"); answer_cb(cb_id)
        send_msg(uid, "🆔 Send <b>User ID</b> to remove from admins:"); return
    if data == "adm_upi": show_upi_menu(uid, message_id, cb_id); return
    if data == "adm_edit_upi_id":
        set_flow(uid, "adm_edit_upi_id"); answer_cb(cb_id)
        send_msg(uid, "💳 Send new <b>UPI ID</b>:"); return
    if data == "adm_edit_upi_name":
        set_flow(uid, "adm_edit_upi_name"); answer_cb(cb_id)
        send_msg(uid, "💳 Send new <b>UPI Name</b>:"); return
    if data == "adm_logout":
        set_admin_authed(uid, False); answer_cb(cb_id, "✅ Logged out")
        edit_msg(uid, message_id, "🚪 Logged out. Send /admin to login again."); return

    answer_cb(cb_id, "Unknown action")

# ============================================================
#  MESSAGE ROUTER
# ============================================================
def handle_message(msg):
    user = msg["from"]
    uid = user["id"]
    text = msg.get("text", "") or msg.get("caption", "")

    _, is_new = ensure_user(user)
    if is_new: notify_admins_new_user(user)

    if is_banned(uid) and not is_admin_uid(uid):
        send_msg(uid, "🚫 You have been banned from using this bot."); return

    if text == "/start": handle_start(uid); return
    if text == "/admin": handle_admin_command(uid); return
    if text == "/cancel":
        clear_flow(uid); send_msg(uid, "✅ Cancelled. Send /start to continue."); return
    if text == "/id": send_msg(uid, f"🆔 Your ID: <code>{uid}</code>"); return

    flow, data = get_flow(uid)

    if flow == "admin_login": handle_admin_login(uid, text); return
    if flow == "ask_email": handle_email_input(uid, text); return
    if flow == "adm_deliver": handle_delivery_content(uid, msg); return
    if flow and flow.startswith("adm_add_prod_"):
        handle_add_product(uid, text, msg); return
    if flow and flow.startswith("adm_edit_prod_"):
        if flow == "adm_edit_prod_image" and msg and "photo" in msg:
            pid = str(data.get("id")); products = get_products()
            for p in products:
                if str(p["id"]) == pid: p["image"] = msg["photo"][-1]["file_id"]; break
            save("products", products); clear_flow(uid); send_msg(uid, "✅ Image updated!"); return
        handle_edit_product_flow(uid, text, flow, data); return
    if flow and flow.startswith("adm_edit_msg_"):
        handle_edit_message_flow(uid, text, flow); return
    if flow == "adm_ban_lookup": handle_ban_lookup(uid, text); return
    if flow == "adm_add_admin_id":
        try: target = int(text.strip())
        except Exception: send_msg(uid, "❌ Invalid ID. Try again:"); return
        s = get_settings()
        if target not in s.get("admins", []):
            s.setdefault("admins", []).append(target); save("settings", s)
            send_msg(uid, f"✅ <code>{target}</code> is now admin.")
        else: send_msg(uid, "⚠️ Already admin.")
        clear_flow(uid); return
    if flow == "adm_rem_admin_id":
        try: target = int(text.strip())
        except Exception: send_msg(uid, "❌ Invalid ID. Try again:"); return
        s = get_settings(); admins = s.get("admins", [])
        if target in admins:
            admins.remove(target); s["admins"] = admins; save("settings", s)
            send_msg(uid, f"✅ Removed <code>{target}</code>.")
        else: send_msg(uid, "❌ Not an admin.")
        clear_flow(uid); return
    if flow and flow.startswith("adm_edit_upi_"):
        handle_edit_upi_flow(uid, text, flow); return
    if flow and flow.startswith("adm_broadcast_"):
        handle_broadcast_content(uid, msg, flow, data); return

    if not text: return
    send_msg(uid, "❓ Unknown command. Send /start for menu or /admin for admin panel.")

# ============================================================
#  FLASK ROUTES
# ============================================================
@app.route("/", methods=["GET"])
def index():
    return "Bot is running ✅"

@app.route("/api/webhook", methods=["POST"])
def webhook():
    try:
        init_data()
        update = request.get_json(force=True)
        if "message" in update:
            try: handle_message(update["message"])
            except Exception as e:
                import traceback; traceback.print_exc()
        elif "callback_query" in update:
            try: handle_callback(update["callback_query"])
            except Exception as e:
                import traceback; traceback.print_exc()
        return jsonify({"ok": True})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/set_webhook", methods=["GET"])
def set_webhook():
    url = request.host_url.rstrip("/") + "/api/webhook"
    r = requests.get(f"{BASE_URL}/setWebhook",
                     params={"url": url, "allowed_updates": ["message", "callback_query"]})
    return jsonify({"webhook_response": r.json(), "url": url})
