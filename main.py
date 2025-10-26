import os, sqlite3, asyncio, re
from pathlib import Path
from datetime import date, datetime, timedelta, time
from contextlib import closing
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

# ====== ENV ======
ENV_PATH = Path(__file__).with_name(".env")
load_dotenv(ENV_PATH, override=True)
TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise RuntimeError("Isi BOT_TOKEN di file .env dengan token dari BotFather")

DB = "data.db"
DEFAULT_TZ = "Asia/Amman"
DEFAULT_REM_HOUR = 9  # 09:00

# ====== DB ======
def db():
    return sqlite3.connect(DB)

def init_db():
    with closing(db()) as conn, conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            preferred_cycle_days INTEGER,
            tz TEXT DEFAULT 'Asia/Amman',
            reminder_hour INTEGER DEFAULT 9
        )""")
        conn.execute("""
        CREATE TABLE IF NOT EXISTS periods(
            user_id INTEGER NOT NULL,
            start_date TEXT NOT NULL
        )""")
        # untuk kompatibilitas kalau tabel lama belum punya kolom
        try: conn.execute("ALTER TABLE users ADD COLUMN tz TEXT DEFAULT 'Asia/Amman'")
        except Exception: pass
        try: conn.execute("ALTER TABLE users ADD COLUMN reminder_hour INTEGER DEFAULT 9")
        except Exception: pass

def ensure_user(uid:int):
    with closing(db()) as conn, conn:
        cur = conn.execute("SELECT user_id FROM users WHERE user_id=?", (uid,))
        if not cur.fetchone():
            conn.execute("INSERT INTO users(user_id, tz, reminder_hour) VALUES(?,?,?)", (uid, DEFAULT_TZ, DEFAULT_REM_HOUR))

def set_pref_cycle(uid:int, days:int):
    with closing(db()) as conn, conn:
        conn.execute("UPDATE users SET preferred_cycle_days=? WHERE user_id=?", (days, uid))

def get_user_prefs(uid:int):
    with closing(db()) as conn, conn:
        cur = conn.execute("SELECT preferred_cycle_days, tz, reminder_hour FROM users WHERE user_id=?", (uid,))
        row = cur.fetchone()
        if not row: return None, DEFAULT_TZ, DEFAULT_REM_HOUR
        return row[0], (row[1] or DEFAULT_TZ), (row[2] or DEFAULT_REM_HOUR)

def set_reminder_hour(uid:int, h:int):
    with closing(db()) as conn, conn:
        conn.execute("UPDATE users SET reminder_hour=? WHERE user_id=?", (h, uid))

def add_period(uid: int, d: date):
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO periods(user_id,start_date) VALUES(?,?)", (uid, d.isoformat()))

def delete_period(uid:int, d:date)->bool:
    with closing(db()) as conn, conn:
        cur = conn.execute("DELETE FROM periods WHERE user_id=? AND start_date=?", (uid, d.isoformat()))
        return cur.rowcount > 0

def delete_last(uid:int)->bool:
    with closing(db()) as conn, conn:
        cur = conn.execute("SELECT rowid, start_date FROM periods WHERE user_id=? ORDER BY start_date DESC LIMIT 1", (uid,))
        row = cur.fetchone()
        if not row: return False
        conn.execute("DELETE FROM periods WHERE rowid=?", (row[0],))
        return True

def get_periods(uid: int):
    with closing(db()) as conn, conn:
        cur = conn.execute("SELECT start_date FROM periods WHERE user_id=? ORDER BY start_date", (uid,))
        return [date.fromisoformat(r[0]) for r in cur.fetchall()]

# ====== LOGIKA ======
def cycle_lengths(starts: list[date]):
    return [(starts[i+1]-starts[i]).days for i in range(len(starts)-1)]

def avg_cycle(starts: list[date], pref:int|None):
    if pref:
        return pref
    lens = cycle_lengths(starts)
    if not lens: return None
    last = lens[-3:] if len(lens) >= 3 else lens
    return round(sum(last)/len(last))

def next_pred(starts: list[date], pref:int|None):
    if not starts: return None
    avgd = avg_cycle(starts, pref)
    if not avgd: return None
    return starts[-1] + timedelta(days=avgd)

# ====== FORMAT TANGGAL DENGAN HARI ======
HARI_ID = ["Senin","Selasa","Rabu","Kamis","Jumat","Sabtu","Minggu"]
def fmt_tgl(d: date) -> str:
    return f"{HARI_ID[d.weekday()]}, {d.strftime('%d-%m-%Y')}"

# ====== PARSER TANGGAL (pemula friendly) ======
def parse_date(arg: str | None) -> date:
    """Dukung: DD-MM-YYYY (utama), YYYY-MM-DD, DD/MM/YYYY, kemarin, minggu lalu, bulan lalu, -5d/+2d."""
    if not arg or arg.strip()=="":
        return date.today()
    s = arg.strip().lower()

    if s in {"hari ini","today"}:   return date.today()
    if s in {"kemarin","kemaren","yesterday"}: return date.today() - timedelta(days=1)
    if s in {"minggu lalu"}:        return date.today() - timedelta(days=7)
    if s in {"bulan lalu"}:         return date.today() - timedelta(days=30)

    m = re.fullmatch(r"([+-]?\d+)\s*d?", s)
    if m: return date.today() + timedelta(days=int(m.group(1)))

    fmts = ["%d-%m-%Y","%d/%m/%Y","%d-%m-%y","%d/%m/%y","%Y-%m-%d","%Y/%m/%d"]
    for fmt in fmts:
        try: return datetime.strptime(s, fmt).date()
        except ValueError: pass
    raise ValueError("format tanggal tidak dikenali")

# ====== UI ======
def main_keyboard():
    today = fmt_tgl(date.today())
    yesterday = fmt_tgl(date.today() - timedelta(days=1))
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(f"🩸 Haid hari ini ({today})")],
            [KeyboardButton(f"🕘 Kemarin ({yesterday})")],
            [KeyboardButton("🔮 Prediksi"), KeyboardButton("📜 Riwayat")],
        ],
        resize_keyboard=True
    )

HELP = (
"Perintah:\n"
"• /haid <DD-MM-YYYY> – catat mulai haid (contoh: /haid 26-10-2025)\n"
"  Bisa juga: /haid kemarin | /haid minggu lalu | /haid -5d\n"
"• /prediksi – lihat tanggal perkiraan berikutnya\n"
"• /riwayat – lihat catatan terakhir & rata-rata siklus\n"
"• /panjang <15-60> – set panjang siklus favorit (mis. /panjang 28)\n"
"• /ingatjam <0-23> – ubah jam pengingat harian (default 09:00)\n"
"• /hapus <DD-MM-YYYY> – hapus catatan di tanggal itu\n"
"• /hapus_terakhir – hapus catatan terakhir\n"
"• /bantuan – lihat bantuan"
)

# ====== PENGINGAT (Job Queue) ======
async def daily_check(context):
    """Kirim pengingat D-3/D-1/D0."""
    uid = context.job.data["uid"]
    pref, tz, hour = get_user_prefs(uid)
    starts = get_periods(uid)
    pred = next_pred(starts, pref)
    if not pred: return
    today = datetime.now(ZoneInfo(tz)).date()
    days_left = (pred - today).days
    if days_left in (3,1,0):
        if days_left > 0:
            msg = f"🔔 Pengingat: Perkiraan haid {fmt_tgl(pred)} (D-{days_left})."
        else:
            msg = f"🔔 Hari ini {fmt_tgl(pred)} adalah perkiraan mulainya haid."
        try:
            await context.bot.send_message(chat_id=uid, text=msg)
        except Exception:
            pass

def schedule_daily(app: Application, uid:int):
    """Jadwalkan ulang job harian sesuai preferensi user."""
    _, tz, hour = get_user_prefs(uid)
    # hapus job lama
    for j in app.job_queue.get_jobs_by_name(f"daily_{uid}"):
        j.schedule_removal()
    # set job baru
    app.job_queue.run_daily(
        daily_check,
        time=time(hour=hour, minute=0, second=0, tzinfo=ZoneInfo(tz)),
        days=(0,1,2,3,4,5,6),
        data={"uid": uid},
        name=f"daily_{uid}"
    )

# ====== COMMANDS ======
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    schedule_daily(context.application, uid)
    _, tz, hour = get_user_prefs(uid)
    await update.message.reply_text(
        "Halo! 🌷 Aku bantu catat kalender haid sayangg yaa.\n\n"
        f"Pengingat harian aktif pukul **{hour:02d}:00** {tz} (D-3/D-1/H).\n"
        "Format tanggal **utama**: DD-MM-YYYY (contoh 26-10-2025).\n"
        "Coba tombol cepat di bawah ya 👇",
        reply_markup=main_keyboard()
    )

async def bantuan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP)

async def haid_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)

    arg = " ".join(context.args) if context.args else ""
    try:
        d = parse_date(arg)
    except Exception:
        await update.message.reply_text(
            "Format tanggal nggak dikenali.\nContoh:\n"
            "• /haid 26-10-2025  (DD-MM-YYYY)\n"
            "• /haid kemarin | minggu lalu | bulan lalu\n"
            "• /haid -5d  (5 hari yang lalu)"
        )
        return

    starts_before = get_periods(uid)
    predicted = next_pred(starts_before, get_user_prefs(uid)[0])

    add_period(uid, d)

    starts_after = get_periods(uid)
    pref, _, _ = get_user_prefs(uid)
    avgd = avg_cycle(starts_after, pref)
    pred_next = next_pred(starts_after, pref)

    lines = [f"✅ Tercatat mulai haid: **{fmt_tgl(d)}**."]
    if predicted:
        diff = (d - predicted).days
        if diff == 0: lines.append("Tepat sesuai perkiraan. 🎯")
        elif diff > 0: lines.append(f"Terlambat **{diff} hari** dari perkiraan. ⏰")
        else: lines.append(f"Lebih awal **{abs(diff)} hari** dari perkiraan. ⏱️")
    if avgd: lines.append(f"Rata-rata siklus saat ini: **{avgd} hari**.")
    if pred_next: lines.append(f"Perkiraan berikutnya: **{fmt_tgl(pred_next)}**.")
    # mini progress bar
    if pred_next:
        today = date.today()
        last = starts_after[-1]
        passed = max(0, (today - last).days)
        total = avgd or 1
        filled = min(10, round(10 * passed / total))
        bar = "█"*filled + "░"*(10-filled)
        lines.append(f"Progres siklus: {bar} ({passed}/{total} hari)")

    # pastikan job reminder aktif
    schedule_daily(context.application, uid)

    await update.message.reply_markdown("\n".join(lines), reply_markup=main_keyboard())

async def prediksi_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    starts = get_periods(uid)
    if not starts:
        await update.message.reply_text("Belum ada data. Mulai dengan ketik **/haid** atau tekan *Haid hari ini*.", reply_markup=main_keyboard())
        return
    pref, _, _ = get_user_prefs(uid)
    avgd = avg_cycle(starts, pref)
    pred = next_pred(starts, pref)
    if not pred:
        await update.message.reply_text("Data belum cukup untuk prediksi.", reply_markup=main_keyboard())
        return
    delta = (pred - date.today()).days
    status = f"D-{delta}" if delta > 0 else ("Hari ini!" if delta == 0 else f"Lewat {abs(delta)} hari")
    await update.message.reply_text(
        f"🔮 Perkiraan berikutnya: **{fmt_tgl(pred)}**\n"
        f"Rata-rata siklus: **{avgd} hari**\n"
        f"Status: {status}",
        reply_markup=main_keyboard()
    )

async def riwayat_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    starts = get_periods(uid)
    if not starts:
        await update.message.reply_text("Belum ada catatan. Gunakan **/haid** untuk mulai mencatat.", reply_markup=main_keyboard())
        return
    pref, _, _ = get_user_prefs(uid)
    avgd = avg_cycle(starts, pref)
    lines = ["📜 Riwayat (maks 6 terakhir):"]
    lines += ["• " + fmt_tgl(d) for d in starts[-6:]]
    if len(starts) >= 2:
        lens = cycle_lengths(starts)
        lines.append(f"\nSiklus terakhir: **{lens[-1]} hari**")
    if avgd:
        lines.append(f"Rata-rata (≤3 terakhir{', override' if pref else ''}): **{avgd} hari**")
    await update.message.reply_markdown("\n".join(lines), reply_markup=main_keyboard())

async def panjang_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not context.args:
        await update.message.reply_text("Contoh: /panjang 28", reply_markup=main_keyboard()); return
    try:
        days = int(context.args[0])
        if not (15 <= days <= 60): raise ValueError
    except Exception:
        await update.message.reply_text("Masukkan angka 15–60. Contoh: /panjang 28", reply_markup=main_keyboard()); return
    set_pref_cycle(uid, days)
    schedule_daily(context.application, uid)
    await update.message.reply_text(f"✅ Panjang siklus favorit di-set ke **{days} hari**. Prediksi akan memakai angka ini.", reply_markup=main_keyboard())

async def ingatjam_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not context.args:
        _, tz, hour = get_user_prefs(uid)
        await update.message.reply_text(f"Pengingat saat ini: **{hour:02d}:00** {tz}\nContoh ubah: /ingatjam 7", reply_markup=main_keyboard()); return
    try:
        h = int(context.args[0])
        if not (0 <= h <= 23): raise ValueError
    except Exception:
        await update.message.reply_text("Masukkan jam 0–23. Contoh: /ingatjam 7", reply_markup=main_keyboard()); return
    set_reminder_hour(uid, h)
    schedule_daily(context.application, uid)
    await update.message.reply_text(f"🔔 Jam pengingat diubah ke **{h:02d}:00**.", reply_markup=main_keyboard())

async def hapus_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    if not context.args:
        await update.message.reply_text("Contoh: /hapus 26-10-2025  (DD-MM-YYYY)", reply_markup=main_keyboard()); return
    try:
        d = parse_date(" ".join(context.args))
    except Exception:
        await update.message.reply_text("Tanggal tidak dikenali. Pakai format DD-MM-YYYY, atau kata seperti 'kemarin'.", reply_markup=main_keyboard()); return
    ok = delete_period(uid, d)
    if ok:
        await update.message.reply_text(f"🗑️ Dihapus: {fmt_tgl(d)}", reply_markup=main_keyboard())
    else:
        await update.message.reply_text(f"Tidak ada catatan pada {fmt_tgl(d)}.", reply_markup=main_keyboard())

async def hapus_last_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    ok = delete_last(uid)
    await update.message.reply_text("🗑️ Catatan terakhir dihapus." if ok else "Tidak ada catatan untuk dihapus.", reply_markup=main_keyboard())

# ====== Handler tombol teks (ReplyKeyboard) ======
async def on_text_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (update.message.text or "").lower().strip()
    if "haid hari ini" in txt:
        return await haid_cmd(update, context)
    if "kemarin" in txt:
        context.args = ["kemarin"]
        return await haid_cmd(update, context)
    if "prediksi" in txt:
        return await prediksi_cmd(update, context)
    if "riwayat" in txt:
        return await riwayat_cmd(update, context)
    await update.message.reply_text("Pakai tombol atau perintah. Lihat /bantuan 😊", reply_markup=main_keyboard())

# ====== ENTRYPOINT ======
def main():
    init_db()
    if os.name == "nt":
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        except Exception:
            pass
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("bantuan", bantuan_cmd))
    app.add_handler(CommandHandler("haid", haid_cmd))
    app.add_handler(CommandHandler("prediksi", prediksi_cmd))
    app.add_handler(CommandHandler("riwayat", riwayat_cmd))
    app.add_handler(CommandHandler("panjang", panjang_cmd))
    app.add_handler(CommandHandler("ingatjam", ingatjam_cmd))
    app.add_handler(CommandHandler("hapus", hapus_cmd))
    app.add_handler(CommandHandler("hapus_terakhir", hapus_last_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text_buttons))

    # start job pengingat untuk user yang sudah ada
    with closing(db()) as conn:
        cur = conn.execute("SELECT user_id FROM users")
        for (uid,) in cur.fetchall():
            try: schedule_daily(app, uid)
            except Exception: pass

    app.run_polling(close_loop=False)

from web_keepalive import start as keepalive
keepalive()

if __name__ == "__main__":
    main()
