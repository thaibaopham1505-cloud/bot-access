import asyncio
import datetime
import io
import json
import os
import re
from threading import Thread
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord
from discord.ext import commands
from flask import Flask
from google.oauth2 import service_account
from googleapiclient.discovery import build

# ================= KEEP ALIVE WEB SERVER =================
app = Flask("")


@app.route("/")
def home():
  return "Bot is alive!"


def run_web():
  port = int(os.environ.get("PORT", 8080))
  app.run(host="0.0.0.0", port=port)


def keep_alive():
  t = Thread(target=run_web)
  t.daemon = True
  t.start()


# ================= CẤU HÌNH CHUNG =================
try:
  TZ_VN = ZoneInfo("Asia/Ho_Chi_Minh")
except ZoneInfoNotFoundError:
  TZ_VN = datetime.timezone(datetime.timedelta(hours=7))

intents = discord.Intents.default()
intents.message_content = True
intents.reactions = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)

SCOPES = ["https://www.googleapis.com/auth/drive"]
SERVICE_ACCOUNT_FILE = "credentials.json"
USER_DATA_FILE = "user_emails.json"
BONUS_FILE = "user_bonus.json"
PENDING_TEASER_FILE = "pending_teaser.json"
MESSAGE_MAP_FILE = "message_drive_map.json"
PENDING_UPLOAD_FILE = "pending_upload.json"
SUSPECT_FILE = "suspect_users.json"
TICKET_FILE = "ticket_config.json"
TICKET_QR_FILE = "ticket_qr.png"
GRANTED_LOG_FILE = "granted_drive_history.json"

ADMIN_DISCORD_ID = 1147472701410263041
SUPPLIER_ROLE_NAME = "Supplier"
WELCOME_CHANNEL_ID = 1578977253839081613
MAIL_CHANNEL_MENTION = "<#1578980935901126726>"
DEFAULT_DAILY_LIMIT = 2

user_limits: dict[int, dict] = {}
draft_ticket_notes: dict[int, dict] = {}
staged_uploads: dict[int, dict] = {}

PUBLIC_TICKET_PANEL_TEXT = (
    "🎟️ **PREMIUM TICKET**\n"
    "> Want to upgrade to **Premium** access? Follow the instructions below to"
    " open your ticket and complete your request.\n\n"
    "📌 **How to buy Premium:**\n"
    "1. Prepare your Discord ID and registered Gmail.\n"
    "2. Contact the admin / open a ticket with your payment proof.\n"
    "3. Wait for role & quota upgrade confirmation."
)

DEFAULT_DM_TICKET_NOTE = (
    "💎 **PREMIUM ACCESS GUIDE & PAYMENT**\n"
    "> Admin chưa cập nhật nội dung `!ticketnote`. Vui lòng liên hệ"
    f" <@{ADMIN_DISCORD_ID}> để được hỗ trợ."
)

RATING_PROMPT_TEXT = (
    "⭐ **PREMIUM EXPERIENCE RATING**\n"
    "> How would you rate your **Premium** experience?\n"
    "> Choose a score from **1 to 10** below:"
)

SCORE_ICONS: dict[int, str] = {
    1: "🤬",
    2: "😡",
    3: "😠",
    4: "😒",
    5: "😐",
    6: "🙂",
    7: "😌",
    8: "🤩",
    9: "😍",
    10: "🥰",
}


# ================= TIỆN ÍCH JSON & THỜI GIAN =================
def load_json(filename: str) -> dict:
  if os.path.exists(filename):
    with open(filename, "r", encoding="utf-8") as f:
      try:
        data = json.load(f)
        return data if isinstance(data, dict) else {}
      except Exception:
        return {}
  return {}


def save_json(filename: str, data: dict) -> None:
  with open(filename, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=4)


def now_vn() -> datetime.datetime:
  return datetime.datetime.now(TZ_VN)


def get_resets_after_str() -> str:
  current = now_vn()
  next_midnight = (current + datetime.timedelta(days=1)).replace(
      hour=0, minute=0, second=0, microsecond=0
  )
  total_minutes = max(0, int((next_midnight - current).total_seconds() // 60))
  hours, minutes = divmod(total_minutes, 60)
  return f"{hours:02d}:{minutes:02d}"


def load_user_emails() -> dict:
  return load_json(USER_DATA_FILE)


def save_user_emails(data: dict) -> None:
  save_json(USER_DATA_FILE, data)


def is_suspect_user(user_id: int) -> bool:
  suspect_data = load_json(SUSPECT_FILE)
  return bool(suspect_data.get(str(user_id), False))


def is_admin_user(
    user: discord.abc.User, guild: discord.Guild | None = None
) -> bool:
  if user.id == ADMIN_DISCORD_ID:
    return True
  if guild and isinstance(user, discord.Member):
    return user.guild_permissions.administrator
  return False


def can_upload_drive(
    user: discord.abc.User, guild: discord.Guild | None = None
) -> bool:
  if is_admin_user(user, guild):
    return True
  if guild and isinstance(user, discord.Member):
    return any(
        r.name.strip().lower() == SUPPLIER_ROLE_NAME.lower() for r in user.roles
    )
  for g in bot.guilds:
    member = g.get_member(user.id)
    if member and any(
        r.name.strip().lower() == SUPPLIER_ROLE_NAME.lower()
        for r in member.roles
    ):
      return True
  return False


def load_ticket_config() -> dict:
  data = load_json(TICKET_FILE)
  return {
      "note": data.get("note", DEFAULT_DM_TICKET_NOTE),
      "qr_path": data.get("qr_path"),
  }


def save_ticket_config(text: str, qr_path: str | None) -> None:
  save_json(TICKET_FILE, {"note": text, "qr_path": qr_path})


def build_ticket_embed_with_qr(
    note_text: str,
    qr_path: str | None = None,
    qr_bytes: bytes | None = None,
) -> tuple[discord.Embed, discord.File | None]:
  embed = discord.Embed(
      description=note_text,
      color=discord.Color.blue(),
  )
  filename = "payment_qr.png"
  if qr_bytes:
    embed.set_image(url=f"attachment://{filename}")
    return embed, discord.File(io.BytesIO(qr_bytes), filename=filename)
  if qr_path and os.path.exists(qr_path):
    embed.set_image(url=f"attachment://{filename}")
    return embed, discord.File(qr_path, filename=filename)
  return embed, None


def has_already_received_access(user_id: int, item_id: str) -> bool:
  history = load_json(GRANTED_LOG_FILE)
  user_items = history.get(str(user_id), [])
  return item_id in user_items


def mark_access_granted(user_id: int, item_id: str) -> None:
  history = load_json(GRANTED_LOG_FILE)
  user_items = history.get(str(user_id), [])
  if item_id not in user_items:
    user_items.append(item_id)
  history[str(user_id)] = user_items
  save_json(GRANTED_LOG_FILE, history)


def extract_drive_id(url_or_id: str) -> str | None:
  if not url_or_id:
    return None
  pattern = r"drive\.google\.com/(?:file/d/|drive/folders/|folderview\?id=|open\?id=)([a-zA-Z0-9_-]+)"
  match = re.search(pattern, url_or_id.strip())
  if match:
    return match.group(1)
  if re.fullmatch(r"[a-zA-Z0-9_-]{15,}", url_or_id.strip()):
    return url_or_id.strip()
  return None


# ================= GOOGLE DRIVE API =================
def email_already_in_drive_permissions(
    item_id: str, email_to_check: str
) -> bool:
  try:
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE, scopes=SCOPES
    )
    service = build("drive", "v3", credentials=creds)
    target_norm = email_to_check.strip().lower()
    page_token = None

    while True:
      res = (
          service.permissions()
          .list(
              fileId=item_id,
              fields="nextPageToken, permissions(emailAddress, role)",
              pageSize=100,
              pageToken=page_token,
              supportsAllDrives=True,
          )
          .execute()
      )
      for perm in res.get("permissions", []):
        perm_email = (perm.get("emailAddress") or "").strip().lower()
        if perm_email and perm_email == target_norm:
          return True
      page_token = res.get("nextPageToken")
      if not page_token:
        break
    return False
  except Exception as e:
    print(f"[Drive Permission Check Error]: {e}")
    return False


def get_drive_metadata_and_share(item_id: str, email_to_share: str):
  try:
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE, scopes=SCOPES
    )
    service = build("drive", "v3", credentials=creds)

    try:
      meta = (
          service.files()
          .get(
              fileId=item_id,
              fields="name, mimeType, webViewLink",
              supportsAllDrives=True,
          )
          .execute()
      )
      item_name = meta.get("name", "Drive Item")
      is_folder = meta.get("mimeType") == "application/vnd.google-apps.folder"
      web_link = meta.get(
          "webViewLink", f"https://drive.google.com/open?id={item_id}"
      )
    except Exception as e:
      print(f"[Drive Metadata Error]: {e}")
      return False, None, None, "Không tìm thấy tệp hoặc thư mục trên Drive!"

    permission_body = {
        "type": "user",
        "role": "reader",
        "emailAddress": email_to_share,
    }
    service.permissions().create(
        fileId=item_id,
        body=permission_body,
        sendNotificationEmail=False,
        supportsAllDrives=True,
    ).execute()

    return True, item_name, web_link, is_folder
  except Exception as e:
    print(f"[Google Drive Permission Error]: {e}")
    return False, None, None, str(e)


def fetch_drive_name_and_link(
    item_id: str, fallback_link: str
) -> tuple[str, str]:
  try:
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE, scopes=SCOPES
    )
    service = build("drive", "v3", credentials=creds)
    meta = (
        service.files()
        .get(
            fileId=item_id,
            fields="name, webViewLink",
            supportsAllDrives=True,
        )
        .execute()
    )
    name = meta.get("name") or item_id
    link = meta.get("webViewLink") or fallback_link
    return name, link
  except Exception:
    return item_id, fallback_link


# ================= DỰNG NỘI DUNG KHUNG DUYỆT LINK =================
def build_drive_request_message(data: dict) -> str:
  uploader_mention = f"<@{data['uploader_id']}>"
  item_name = data["item_name"]
  drive_link = data["drive_link"]
  size_str = data["size_str"]

  if data["is_folder"]:
    files_str = data["files_str"]
    return (
        "✅ **DRIVE ACCESS REQUEST**\n"
        f"> > **👤 Upload by:** {uploader_mention}\n"
        f"> > **📂 Item:** [{item_name}]({drive_link})\n"
        f"> > **📄 File:** `{files_str}`\n"
        f"> > **⚖️ Size:** `{size_str}`\n"
        "-# Select the button below to approve the link"
    )

  duration_str = data["duration_str"]
  return (
      "✅ **DRIVE ACCESS REQUEST**\n"
      f"> > **👤 Upload by:** {uploader_mention}\n"
      f"> > **📂 Item:** [{item_name}]({drive_link})\n"
      f"> > **⏳ Duration:** `{duration_str}`\n"
      f"> > **⚖️ Size:** `{size_str}`\n"
      "-# Select the button below to approve the link"
  )


# ================= VIEW & NÚT TICKET PREMIUM =================
class FinalBillConfirmView(discord.ui.View):

  def __init__(
      self,
      buyer: discord.abc.User,
      bill_bytes: bytes,
      bill_filename: str,
  ):
    super().__init__(timeout=180)
    self.buyer = buyer
    self.bill_bytes = bill_bytes
    self.bill_filename = bill_filename

  @discord.ui.button(
      label="Xác nhận gửi cho Admin",
      style=discord.ButtonStyle.success,
      emoji="✅",
  )
  async def final_send_btn(
      self, interaction: discord.Interaction, button: discord.ui.Button
  ):
    if interaction.user.id != self.buyer.id:
      return

    for child in self.children:
      child.disabled = True
    await interaction.response.edit_message(
        content=(
            "✅ **Đã gửi ảnh bill chuyển khoản cho Admin!** Vui lòng chờ Admin"
            " kiểm tra và nâng cấp Premium cho bạn."
        ),
        view=self,
    )

    try:
      admin_user = bot.get_user(ADMIN_DISCORD_ID) or await bot.fetch_user(
          ADMIN_DISCORD_ID
      )
      if admin_user:
        user_emails = load_user_emails()
        reg_email = user_emails.get(str(interaction.user.id), "Chưa đăng ký")
        sent_time = now_vn().strftime("%H:%M - %d/%m/%Y")

        embed = discord.Embed(
            title="💳 XÁC NHẬN MUA PREMIUM & BILL CHUYỂN KHOẢN",
            description=(
                f"> **👤 Người mua:** {interaction.user.mention}"
                f" (`{interaction.user.name}` | ID: `{interaction.user.id}`)\n"
                f"> **📧 Email đã đăng ký:** `{reg_email}`\n"
                f"> **🕒 Thời gian:** `{sent_time}`\n"
                "> **📌 Thông báo:** Người dùng đã xác nhận mua Premium và"
                " gửi ảnh bill chuyển khoản kèm theo."
            ),
            color=discord.Color.green(),
        )
        bill_file = discord.File(
            io.BytesIO(self.bill_bytes), filename=self.bill_filename
        )
        embed.set_image(url=f"attachment://{self.bill_filename}")
        await admin_user.send(embed=embed, file=bill_file)
    except Exception as e:
      print(f"[Ticket Admin DM Error]: {e}")

  @discord.ui.button(
      label="Hủy",
      style=discord.ButtonStyle.danger,
      emoji="❌",
  )
  async def final_cancel_btn(
      self, interaction: discord.Interaction, button: discord.ui.Button
  ):
    if interaction.user.id != self.buyer.id:
      return

    for child in self.children:
      child.disabled = True
    await interaction.response.edit_message(
        content="❌ Đã hủy gửi bill mua Premium.",
        view=self,
    )


class TicketDecisionView(discord.ui.View):

  def __init__(self, buyer: discord.abc.User):
    super().__init__(timeout=None)
    self.buyer = buyer

  @discord.ui.button(
      label="Xác nhận mua Premium",
      style=discord.ButtonStyle.success,
      emoji="✅",
      custom_id="ticket_confirm_buy_premium_v1",
  )
  async def confirm_buy(
      self, interaction: discord.Interaction, button: discord.ui.Button
  ):
    for child in self.children:
      child.disabled = True
    await interaction.response.edit_message(
        content=(
            "📸 **Vui lòng gửi ảnh bill chuyển khoản** ngay tại đây (trong"
            " vòng 3 phút) để bot gửi cho Admin xác nhận!"
        ),
        view=self,
    )

    def check_bill_image(m: discord.Message) -> bool:
      if m.author.id != interaction.user.id:
        return False
      if m.channel.id != interaction.channel.id:
        return False
      return any(
          att.filename.lower().endswith(
              (".png", ".jpg", ".jpeg", ".webp", ".gif")
          )
          or (att.content_type and att.content_type.startswith("image/"))
          for att in m.attachments
      )

    try:
      bill_msg = await bot.wait_for(
          "message", timeout=180.0, check=check_bill_image
      )
      bill_att = next(
          att
          for att in bill_msg.attachments
          if att.filename.lower().endswith(
              (".png", ".jpg", ".jpeg", ".webp", ".gif")
          )
          or (att.content_type and att.content_type.startswith("image/"))
      )
      bill_bytes = await bill_att.read()
      bill_filename = bill_att.filename or "bill_chuyen_khoan.png"

      preview_embed = discord.Embed(
          title="🔎 XÁC NHẬN GỬI BILL CHO ADMIN",
          description=(
              "Bot đã nhận được ảnh bill chuyển khoản của bạn bên dưới.\n"
              "Bấm **✅ Xác nhận gửi cho Admin** để hoàn tất mua **Premium**!"
          ),
          color=discord.Color.blue(),
      )
      preview_file = discord.File(
          io.BytesIO(bill_bytes), filename=bill_filename
      )
      preview_embed.set_image(url=f"attachment://{bill_filename}")

      await interaction.followup.send(
          embed=preview_embed,
          file=preview_file,
          view=FinalBillConfirmView(
              interaction.user, bill_bytes, bill_filename
          ),
      )
    except asyncio.TimeoutError:
      await interaction.followup.send(
          "⌛ Đã hết thời gian gửi ảnh bill (3 phút). Nếu muốn tiếp tục, vui"
          " lòng bấm lại nút **Buy Premium** ở kênh ticket.",
      )
    except Exception as e:
      print(f"[Ticket Bill Wait Error]: {e}")
      await interaction.followup.send(
          f"❌ Đã xảy ra lỗi khi nhận ảnh bill: `{e}`"
      )

  @discord.ui.button(
      label="Không mua",
      style=discord.ButtonStyle.danger,
      emoji="❌",
      custom_id="ticket_cancel_buy_premium_v1",
  )
  async def cancel_buy(
      self, interaction: discord.Interaction, button: discord.ui.Button
  ):
    for child in self.children:
      child.disabled = True
    await interaction.response.edit_message(
        content="❌ Đã ghi nhận **Không mua** và thông báo tới Admin.",
        view=self,
    )
    try:
      admin_user = bot.get_user(ADMIN_DISCORD_ID) or await bot.fetch_user(
          ADMIN_DISCORD_ID
      )
      if admin_user:
        embed = discord.Embed(
            title="🚫 HỦY MUA PREMIUM",
            description=(
                f"Người dùng {interaction.user.mention} (`{interaction.user.id}`)"
                " đã bấm **Không mua**."
            ),
            color=discord.Color.blue(),
        )
        await admin_user.send(embed=embed)
    except Exception as e:
      print(f"[Ticket Admin DM Cancel Error]: {e}")


class PersistentTicketPanelView(discord.ui.View):

  def __init__(self):
    super().__init__(timeout=None)

  @discord.ui.button(
      label="Buy Premium",
      style=discord.ButtonStyle.primary,
      emoji="💵",
      custom_id="persistent_buy_premium_ticket_v1",
  )
  async def buy_premium_btn(
      self, interaction: discord.Interaction, button: discord.ui.Button
  ):
    await interaction.response.send_message(
        "*Vui lòng kiểm tra tin nhắn riêng với BOT để nhận hướng dẫn mua"
        " Premium!*",
        ephemeral=True,
    )
    cfg = load_ticket_config()
    embed, qr_file = build_ticket_embed_with_qr(
        cfg["note"], qr_path=cfg.get("qr_path")
    )
    try:
      if qr_file:
        await interaction.user.send(
            embed=embed, file=qr_file, view=TicketDecisionView(interaction.user)
        )
      else:
        await interaction.user.send(
            embed=embed, view=TicketDecisionView(interaction.user)
        )
    except discord.Forbidden:
      await interaction.followup.send(
          "⚠️ Không thể gửi tin nhắn riêng cho bạn. Vui lòng bật **Direct"
          " Messages** từ thành viên server.",
          ephemeral=True,
      )


# ================= VIEW ĐÁNH GIÁ PREMIUM (1-5 ĐỎ, 6-10 XANH LÁ) =================
class PremiumRatingView(discord.ui.View):

  def __init__(self):
    super().__init__(timeout=None)
    for score in range(1, 6):
      self.add_item(self._make_score_button(score, row=0))
    for score in range(6, 11):
      self.add_item(self._make_score_button(score, row=1))

  def _make_score_button(self, score: int, row: int) -> discord.ui.Button:
    style = (
        discord.ButtonStyle.danger
        if score <= 5
        else discord.ButtonStyle.success
    )

    btn = discord.ui.Button(
        label=str(score),
        style=style,
        row=row,
        custom_id=f"premium_rating_score_{score}_v1",
    )

    async def on_click(interaction: discord.Interaction):
      icon = SCORE_ICONS[score]
      suffix = ""
      if score == 1:
        suffix = ", địt mẹ mày!"
      elif score == 10:
        suffix = ", yêu em zai"

      msg = (
          f"{icon} {interaction.user.mention} đã đánh giá Premium này **{score}"
          f" điểm**{suffix}"
      )
      await interaction.response.send_message(
          msg,
          allowed_mentions=discord.AllowedMentions(users=True),
      )

    btn.callback = on_click
    return btn


# ================= VIEW NÚT DUYỆT LINK VĨNH CỮU =================
class PersistentUploadView(discord.ui.View):

  def __init__(self, item_id: str | None = None):
    super().__init__(timeout=None)
    self.item_id = item_id

  @discord.ui.button(
      label="Approve Link",
      style=discord.ButtonStyle.green,
      emoji="✅",
      custom_id="persistent_upload_approve_v6_ultimate",
  )
  async def approve_btn(
      self, interaction: discord.Interaction, button: discord.ui.Button
  ):
    await interaction.response.defer(ephemeral=True, thinking=True)

    try:
      user = interaction.user
      user_id = user.id
      user_str_id = str(user_id)
      today_str = now_vn().date().isoformat()
      reset_left = get_resets_after_str()
      user_data = load_user_emails()

      if user_str_id not in user_data:
        msg_no_mail = (
            "⛔ **EMAIL NOT REGISTERED**\n"
            f"> **👤 Member:** {user.mention}\n"
            "> **✉️ Email:** `Not registered`\n"
            f"> **⏳ Action:** Register your Gmail at {MAIL_CHANNEL_MENTION}"
            " first to approve links"
        )
        await interaction.followup.send(msg_no_mail, ephemeral=True)
        return

      target_email = user_data[user_str_id]
      is_admin = user_id == ADMIN_DISCORD_ID

      bonus_data = load_json(BONUS_FILE)
      actual_limit = (
          999999
          if is_admin
          else bonus_data.get(user_str_id, DEFAULT_DAILY_LIMIT)
      )

      if (
          user_id not in user_limits
          or user_limits[user_id]["date"] != today_str
      ):
        user_limits[user_id] = {"date": today_str, "count": 0}

      if not is_admin and user_limits[user_id]["count"] >= actual_limit:
        msg_limit = (
            "⛔ **DAILY APPROVAL LIMIT REACHED**\n"
            f"> **👤 Member:** {user.mention}\n"
            f"> **📧 Email:** `{target_email}`\n"
            f"> **⏳ Remaining approvals:** `0 - resets after {reset_left}`"
        )
        await interaction.followup.send(msg_limit, ephemeral=True)
        return

      target_item_id = self.item_id
      map_data = load_json(MESSAGE_MAP_FILE)
      pending_data = load_json(PENDING_UPLOAD_FILE)

      if not target_item_id and interaction.message:
        mapped = map_data.get(str(interaction.message.id))
        if isinstance(mapped, dict):
          target_item_id = mapped.get("item_id")
        elif isinstance(mapped, str):
          target_item_id = mapped

      if not target_item_id and pending_data:
        keys = list(pending_data.keys())
        if keys:
          target_item_id = keys[-1]

      if not target_item_id:
        await interaction.followup.send(
            "❌ Không tìm thấy thông tin tệp Drive cho nút bấm này.",
            ephemeral=True,
        )
        return

      already_in_drive = await asyncio.to_thread(
          email_already_in_drive_permissions, target_item_id, target_email
      )
      if already_in_drive or (
          not is_admin and has_already_received_access(user_id, target_item_id)
      ):
        mark_access_granted(user_id, target_item_id)
        await interaction.followup.send(
            "*You already have access to this link... 😅*",
            ephemeral=True,
        )
        return

      ok, item_name, web_link, is_folder_or_err = get_drive_metadata_and_share(
          target_item_id, target_email
      )
      if not ok:
        await interaction.followup.send(
            f"❌ Lỗi hệ thống Drive: `{is_folder_or_err}`", ephemeral=True
        )
        return

      if not is_admin:
        user_limits[user_id]["count"] += 1
      mark_access_granted(user_id, target_item_id)

      remaining_val = (
          "∞"
          if is_admin
          else max(0, actual_limit - user_limits[user_id]["count"])
      )

      saved_meta = pending_data.get(target_item_id, {})
      display_name = saved_meta.get("item_name") or item_name
      display_link = saved_meta.get("drive_link") or web_link

      approved_reply = (
          "✅ **DRIVE ACCESS APPROVED**\n"
          f"> > **👤 Approved by:** {user.mention}\n"
          f"> > **📂 Item:** [{display_name}]({display_link})\n"
          f"> > **✉️ Email:** `{target_email}`\n"
          f"> > **⏳ Remaining approvals:** `{remaining_val} (Resets after"
          f" {reset_left})`"
      )
      await interaction.followup.send(approved_reply, ephemeral=True)

      try:
        admin_user = bot.get_user(ADMIN_DISCORD_ID) or await bot.fetch_user(
            ADMIN_DISCORD_ID
        )
        if admin_user:
          approved_at_str = now_vn().strftime("%H:%M - %d/%m/%Y")
          suspect_tag = " 🚨 *(SUSPECT)*" if is_suspect_user(user_id) else ""
          admin_log_msg = (
              "📋 **DRIVE ACCESS STATUS**\n"
              f"> > **👤 Member:** {user.mention}{suspect_tag}\n"
              f"> > **📂 Item:** [{display_name}]({display_link})\n"
              f"> > **📧 Registered email:** `{target_email}`\n"
              f"> > **🕒 Approved at:** `{approved_at_str}`"
          )
          await admin_user.send(admin_log_msg)
      except Exception as e:
        print(f"[Admin DM Notification Error]: {e}")

    except Exception as e:
      print(f"[Button Error]: {e}")
      try:
        await interaction.followup.send(
            f"❌ Đã xảy ra lỗi hệ thống: {e}", ephemeral=True
        )
      except Exception:
        pass


# ================= SỰ KIỆN KHỞI ĐỘNG =================
@bot.event
async def on_ready():
  bot.add_view(PersistentUploadView())
  bot.add_view(PersistentTicketPanelView())
  bot.add_view(TicketDecisionView(discord.Object(id=0)))
  bot.add_view(PremiumRatingView())
  print(f"🤖 Bot đã sẵn sàng phục vụ với tên: {bot.user}")


# ================= LỆNH NHÁI LẠI TIN NHẮN & ẢNH (!ngu) =================
@bot.command(name="ngu")
async def ngu_cmd(ctx: commands.Context, *, mimic_text: str = ""):
  if not is_admin_user(ctx.author, ctx.guild):
    return

  files_to_send: list[discord.File] = []
  for att in ctx.message.attachments:
    files_to_send.append(
        discord.File(io.BytesIO(await att.read()), filename=att.filename)
    )

  if not mimic_text and not files_to_send:
    return

  try:
    await ctx.message.delete()
  except Exception:
    pass

  if files_to_send:
    await ctx.send(
        content=mimic_text if mimic_text else None,
        files=files_to_send,
        allowed_mentions=discord.AllowedMentions(users=True, roles=False),
    )
  else:
    await ctx.send(
        content=mimic_text,
        allowed_mentions=discord.AllowedMentions(users=True, roles=False),
    )


# ================= LỆNH ĐÁNH GIÁ PREMIUM (!rate) =================
@bot.command(name="rate")
async def rate_cmd(ctx: commands.Context):
  if not is_admin_user(ctx.author, ctx.guild):
    return
  try:
    await ctx.message.delete()
  except Exception:
    pass
  await ctx.send(RATING_PROMPT_TEXT, view=PremiumRatingView())


# ================= LỆNH TICKET MUA PREMIUM (!ticket, !ticketnote, !ticketsave) =================
@bot.command(name="ticket")
async def ticket_cmd(ctx: commands.Context):
  if not is_admin_user(ctx.author, ctx.guild):
    return
  embed = discord.Embed(
      description=PUBLIC_TICKET_PANEL_TEXT,
      color=discord.Color.blue(),
  )
  try:
    await ctx.message.delete()
  except Exception:
    pass
  await ctx.send(embed=embed, view=PersistentTicketPanelView())


@bot.command(name="ticketnote")
async def ticketnote_cmd(ctx: commands.Context, *, content_text: str = ""):
  if not isinstance(ctx.channel, discord.DMChannel):
    return
  if not is_admin_user(ctx.author):
    return

  cfg = load_ticket_config()
  cleaned = content_text.strip()

  qr_bytes: bytes | None = None
  for att in ctx.message.attachments:
    if any(
        att.filename.lower().endswith(ext)
        for ext in (".png", ".jpg", ".jpeg", ".webp")
    ):
      qr_bytes = await att.read()
      break

  if not cleaned and not qr_bytes:
    draft_ticket_notes[ctx.author.id] = {
        "note": cfg["note"],
        "qr_bytes": None,
        "qr_path": cfg.get("qr_path"),
    }
    await ctx.send(
        "📝 **Nội dung hướng dẫn mua Premium hiện tại** (gõ `!ticketnote"
        " <nội dung>` kèm ảnh QR hoặc gửi ảnh QR tiếp theo, sau đó gõ"
        " `!ticketsave` để lưu):\n"
        f"```text\n{cfg['note']}\n```"
    )
    return

  formatted = cleaned.replace("\\n", "\n") if cleaned else cfg["note"]
  draft_ticket_notes[ctx.author.id] = {
      "note": formatted,
      "qr_bytes": qr_bytes,
      "qr_path": cfg.get("qr_path") if not qr_bytes else None,
  }

  embed, qr_file = build_ticket_embed_with_qr(
      formatted,
      qr_path=cfg.get("qr_path") if not qr_bytes else None,
      qr_bytes=qr_bytes,
  )
  if qr_file:
    await ctx.send(
        "👀 **Bản nháp hướng dẫn mua Premium** — gõ `!ticketsave` để lưu chính"
        " thức:",
        embed=embed,
        file=qr_file,
    )
  else:
    await ctx.send(
        "👀 **Bản nháp hướng dẫn mua Premium** — gõ `!ticketsave` để lưu chính"
        " thức:",
        embed=embed,
    )


@bot.command(name="ticketsave")
async def ticketsave_cmd(ctx: commands.Context):
  if not isinstance(ctx.channel, discord.DMChannel):
    return
  if not is_admin_user(ctx.author):
    return
  draft = draft_ticket_notes.get(ctx.author.id)
  if not draft:
    await ctx.send(
        "⚠️ Chưa có bản nháp nào. Hãy dùng `!ticketnote <nội dung>` trước."
    )
    return

  qr_path = draft.get("qr_path")
  if draft.get("qr_bytes"):
    with open(TICKET_QR_FILE, "wb") as f:
      f.write(draft["qr_bytes"])
    qr_path = TICKET_QR_FILE

  save_ticket_config(draft["note"], qr_path)
  embed, qr_file = build_ticket_embed_with_qr(draft["note"], qr_path=qr_path)
  if qr_file:
    await ctx.send(
        "✅ **Đã lưu nội dung hướng dẫn mua Premium thành công!**",
        embed=embed,
        file=qr_file,
    )
  else:
    await ctx.send(
        "✅ **Đã lưu nội dung hướng dẫn mua Premium thành công!**",
        embed=embed,
    )


# ================= LỆNH !SUSPECT & !CHANGE =================
@bot.command(name="suspect")
async def suspect_cmd(ctx: commands.Context, target_id: str | None = None):
  if not is_admin_user(ctx.author, ctx.guild):
    return
  if not target_id or not target_id.strip().isdigit():
    await ctx.send("❌ Cú pháp: `!suspect [id user]`", delete_after=8)
    return
  uid_str = target_id.strip()
  suspect_data = load_json(SUSPECT_FILE)
  if suspect_data.get(uid_str):
    del suspect_data[uid_str]
    save_json(SUSPECT_FILE, suspect_data)
    await ctx.send(
        f"✅ Đã gỡ ID `{uid_str}` khỏi danh sách `!suspect`.", delete_after=8
    )
  else:
    suspect_data[uid_str] = True
    save_json(SUSPECT_FILE, suspect_data)
    await ctx.send(
        f"✅ Đã thêm ID `{uid_str}` vào danh sách `!suspect`.", delete_after=8
    )


@bot.command(name="change")
async def change_email_cmd(
    ctx: commands.Context,
    member: discord.Member | None = None,
    new_email: str | None = None,
):
  if not is_admin_user(ctx.author, ctx.guild):
    return
  email_pattern = r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$"
  if (
      not member
      or not new_email
      or not re.match(email_pattern, new_email.strip())
  ):
    await ctx.send("❌ Cú pháp: `!change @user newemail@domain.com`")
    return

  cleaned_mail = new_email.strip()
  user_data = load_user_emails()
  old_email = user_data.get(str(member.id), "None")
  user_data[str(member.id)] = cleaned_mail
  save_user_emails(user_data)

  msg = (
      "🔄 **EMAIL UPDATED**\n"
      f"> **👤 Member:** {member.mention}\n"
      f"> **📧 Previous:** `{old_email}`\n"
      f"> **📧 Current:** `{cleaned_mail}`"
  )
  await ctx.send(msg)


# ================= LỆNH !UPLOAD (LẦN 1: HỎI THÔNG TIN | LẦN 2: ĐĂNG KHUNG Ở KÊNH BẤT KỲ) =================
@bot.command(name="upload")
async def upload_cmd(ctx: commands.Context):
  if not can_upload_drive(ctx.author, ctx.guild):
    return

  staged = staged_uploads.get(ctx.author.id)

  # Lần 2: Đã có dữ liệu đã hỏi từ lần 1 -> gõ !upload ở kênh bất kỳ để đăng khung
  if staged and staged.get("ready"):
    item_id = staged["item_id"]
    item_name = staged["item_name"]
    drive_link = staged["drive_link"]

    pending_data = load_json(PENDING_UPLOAD_FILE)
    pending_data[item_id] = {
        "item_name": item_name,
        "drive_link": drive_link,
    }
    save_json(PENDING_UPLOAD_FILE, pending_data)

    try:
      await ctx.message.delete()
    except Exception:
      pass

    msg_text = build_drive_request_message(staged)
    view = PersistentUploadView(item_id=item_id)
    sent_msg = await ctx.send(
        msg_text,
        view=view,
        allowed_mentions=discord.AllowedMentions(users=True),
    )

    map_data = load_json(MESSAGE_MAP_FILE)
    map_data[str(sent_msg.id)] = {
        "item_id": item_id,
        "item_name": item_name,
        "drive_link": drive_link,
    }
    save_json(MESSAGE_MAP_FILE, map_data)

    del staged_uploads[ctx.author.id]
    return

  # Lần 1: Hỏi file hay folder -> duration hoặc số file -> size -> link drive
  def check_same_user_channel(m: discord.Message):
    return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id

  try:
    await ctx.send(
        "1️⃣ Đây là **file** hay **folder**? Nhập `file` hoặc `folder`:"
    )
    m_type = await bot.wait_for(
        "message", timeout=180.0, check=check_same_user_channel
    )
    is_folder = m_type.content.strip().lower().startswith("folder")

    duration_str = None
    files_str = None

    if is_folder:
      await ctx.send("2️⃣ Nhập **số file** (ví dụ `24` hoặc `24 Files`):")
      m_metric = await bot.wait_for(
          "message", timeout=180.0, check=check_same_user_channel
      )
      raw_f = m_metric.content.strip()
      files_str = f"{raw_f} Files" if raw_f.isdigit() else raw_f
    else:
      await ctx.send("2️⃣ Nhập **Duration** (`MM:SS`, ví dụ `20:00`):")
      m_metric = await bot.wait_for(
          "message", timeout=180.0, check=check_same_user_channel
      )
      duration_str = m_metric.content.strip()

    await ctx.send("3️⃣ Nhập **Size** (ví dụ `6.7 GB`):")
    m_size = await bot.wait_for(
        "message", timeout=180.0, check=check_same_user_channel
    )
    size_str = m_size.content.strip()

    await ctx.send("4️⃣ Nhập **Link Google Drive**:")
    m_link = await bot.wait_for(
        "message", timeout=180.0, check=check_same_user_channel
    )
    raw_link = m_link.content.strip().strip("<>")
    item_id = extract_drive_id(raw_link)
    if not item_id:
      await ctx.send(
          "❌ Link Google Drive không hợp lệ. Vui lòng gõ `!upload` để làm lại."
      )
      return

    item_name, final_link = await asyncio.to_thread(
        fetch_drive_name_and_link, item_id, raw_link
    )

    staged_uploads[ctx.author.id] = {
        "ready": True,
        "uploader_id": ctx.author.id,
        "is_folder": is_folder,
        "item_id": item_id,
        "item_name": item_name,
        "drive_link": final_link,
        "duration_str": duration_str,
        "files_str": files_str,
        "size_str": size_str,
    }

    await ctx.send(
        "✅ Đã lưu thông tin! Bây giờ hãy vào kênh bất kỳ và gõ **`!upload`**"
        " thêm lần nữa để đăng khung duyệt link."
    )

  except asyncio.TimeoutError:
    await ctx.send(
        "⌛ Hết thời gian thao tác `!upload`. Vui lòng gõ `!upload` lại."
    )
  except Exception as e:
    await ctx.send(f"❌ Lỗi trong quá trình `!upload`: {e}")


# ================= LỆNH !TEASER & !TEASER2 =================
@bot.command(name="teaser")
async def teaser_cmd(ctx: commands.Context):
  await ctx.send(
      "📸 Vui lòng gửi từ **1 đến 10 tấm ảnh** cho bài Teaser (gửi xong, gõ"
      " **done** hoặc gửi văn bản luôn):"
  )
  image_bytes_list = []

  def check(m: discord.Message):
    return m.author == ctx.author and m.channel == ctx.channel

  try:
    content_text = None
    while len(image_bytes_list) < 10:
      msg = await bot.wait_for("message", timeout=120.0, check=check)
      if msg.content.lower() == "done":
        break
      for att in msg.attachments:
        if any(
            att.filename.lower().endswith(ext)
            for ext in [".png", ".jpg", ".jpeg", ".webp"]
        ):
          image_bytes_list.append(await att.read())
          if len(image_bytes_list) >= 10:
            break
      if (
          len(image_bytes_list) > 0
          and not msg.attachments
          and msg.content.lower() != "done"
      ):
        content_text = msg.content
        break

    if not image_bytes_list:
      await ctx.send("❌ Bạn chưa gửi tấm ảnh nào.")
      return

    if content_text is None:
      await ctx.send(
          "✍️ Đã nhận ảnh! Bây giờ hãy gửi **đoạn văn nội dung** bài viết"
          " teaser:"
      )
      text_msg = await bot.wait_for("message", timeout=120.0, check=check)
      content_text = text_msg.content

    save_json(
        PENDING_TEASER_FILE,
        {
            "content_text": content_text,
            "images": [list(b) for b in image_bytes_list[:10]],
        },
    )
    await ctx.send(
        "✅ Đã lưu thông tin Teaser! Bây giờ bạn hãy gõ lệnh `!teaser2` ở kênh"
        " muốn đăng bài."
    )
  except Exception as e:
    await ctx.send(f"❌ Đã xảy ra lỗi hoặc hết thời gian: {e}")


@bot.command(name="teaser2")
async def teaser2_cmd(ctx: commands.Context):
  data = load_json(PENDING_TEASER_FILE)
  if not data or "images" not in data:
    await ctx.send(
        "❌ Chưa có dữ liệu teaser nào được tạo. Hãy gõ `!teaser` trước."
    )
    return

  content_text = data.get("content_text", "").strip()
  raw_images = data.get("images", [])
  files_to_send = [
      discord.File(io.BytesIO(bytes(b)), filename=f"teaser_{idx+1}.jpg")
      for idx, b in enumerate(raw_images)
  ]
  embed = discord.Embed(description=content_text, color=discord.Color.blue())
  await ctx.send(content="@everyone", embed=embed, files=files_to_send)

  if os.path.exists(PENDING_TEASER_FILE):
    os.remove(PENDING_TEASER_FILE)


# ================= XỬ LÝ MENTION ADD ROLE (@bot @user @role), ĐĂNG KÝ EMAIL & HẠN MỨC =================
@bot.event
async def on_message(message: discord.Message):
  if message.author.bot:
    return

  content = message.content.strip()
  user_str_id = str(message.author.id)

  # 1) Cú pháp: @bot @user @role
  if (
      bot.user
      and message.guild
      and bot.user in message.mentions
      and is_admin_user(message.author, message.guild)
  ):
    target_members = [m for m in message.mentions if m.id != bot.user.id]
    target_roles = [r for r in message.role_mentions if not r.is_default()]
    if target_members and target_roles:
      try:
        await message.delete()
      except Exception:
        pass

      for target_mem in target_members:
        try:
          await target_mem.add_roles(*target_roles)
        except Exception as e:
          await message.channel.send(
              f"❌ Không thể cấp role cho {target_mem.mention}: {e}",
              allowed_mentions=discord.AllowedMentions.none(),
              delete_after=8,
          )
          return

      role_names = ", ".join(f"`{r.name}`" for r in target_roles)
      member_names = ", ".join(f"`{m.display_name}`" for m in target_members)
      await message.channel.send(
          f"✅ Đã cấp role {role_names} cho {member_names}.",
          allowed_mentions=discord.AllowedMentions.none(),
          delete_after=6,
      )
      return

  # 2) Lệnh đặt hạn mức trực tiếp: ![số] @user
  if content.startswith("!"):
    match_custom_limit = re.match(r"^!(\d+)\s+<@!?(\d+)>$", content)
    if match_custom_limit and is_admin_user(message.author, message.guild):
      new_limit = int(match_custom_limit.group(1))
      target_uid = match_custom_limit.group(2)
      target_uid_int = int(target_uid)
      today_str = now_vn().date().isoformat()
      reset_left = get_resets_after_str()

      bonus_data = load_json(BONUS_FILE)
      bonus_data[target_uid] = new_limit
      save_json(BONUS_FILE, bonus_data)

      used_today = 0
      if (
          target_uid_int in user_limits
          and user_limits[target_uid_int]["date"] == today_str
      ):
        used_today = user_limits[target_uid_int]["count"]

      remaining_after_set = max(0, new_limit - used_today)
      limit_msg = (
          "🎟️ **APPROVAL LIMIT UPDATED**\n"
          f"> ** Updated by:** {message.author.mention}\n"
          f"> **👤 Member:** <@{target_uid}>\n"
          f"> **🔢 New limit:** `{new_limit}` approvals\n"
          f"> **⏳ Remaining approvals:** `{remaining_after_set} - resets after"
          f" {reset_left}`"
      )
      await message.reply(limit_msg)
      return

  # 3) Đăng ký email
  email_pattern = r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$"
  if re.match(email_pattern, content):
    user_data = load_user_emails()
    if user_str_id in user_data:
      invalid_msg = (
          "❌ **INVALID EMAIL**\n"
          f"> **👤 Member:** {message.author.mention}\n"
          f"> **📧 Provided:** `{content}`\n"
          "> **⚠️ Reason:** Invalid email format or domain"
      )
      await message.reply(invalid_msg)
      return

    user_data[user_str_id] = content
    save_user_emails(user_data)

    registered_msg = (
        "✉️ **EMAIL REGISTERED**\n"
        f"> **👤 Member:** {message.author.mention}\n"
        f"> **📧 Registered email:** `{content}`"
    )
    await message.reply(registered_msg)
    return

  await bot.process_commands(message)


keep_alive()
bot.run(os.environ["DISCORD_TOKEN"].strip())
