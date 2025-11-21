import logging
import random
import string
import os
import re
import html
import psycopg2
from psycopg2.extras import RealDictCursor
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, CallbackQueryHandler, filters, ContextTypes

# ========== CONFIG ==========
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")

ADMINS = [7581541962, 2001575810, 8405289387, 6999316166, 7900061418]

# ========== LOGGER ==========
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
# Suppress httpx INFO logs to prevent token exposure in URLs
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx._client").setLevel(logging.WARNING)

# ========== DATABASE ==========
def get_db_connection():
    """Get database connection"""
    return psycopg2.connect(DATABASE_URL)

def init_db():
    """Initialize database tables"""
    conn = get_db_connection()
    cur = conn.cursor()
    
    # Create format_messages table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS format_messages (
            id SERIAL PRIMARY KEY,
            chat_id BIGINT NOT NULL,
            message_id BIGINT NOT NULL,
            seller TEXT NOT NULL,
            buyer TEXT NOT NULL,
            amount TEXT NOT NULL,
            rate TEXT NOT NULL,
            chain TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(chat_id, message_id)
        )
    """)
    
    # Create deal_messages table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS deal_messages (
            id SERIAL PRIMARY KEY,
            chat_id BIGINT NOT NULL,
            message_id BIGINT NOT NULL,
            deal_id TEXT NOT NULL,
            seller TEXT NOT NULL,
            buyer TEXT NOT NULL,
            received_amount DECIMAL(10, 2) NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            closed_at TIMESTAMP,
            UNIQUE(chat_id, message_id)
        )
    """)
    
    conn.commit()
    cur.close()
    conn.close()
    logging.info("✅ Database initialized successfully")

# ========== FORMAT PARSER ==========
def parse_format(text):
    """
    Parse the format:
    Seller -
    Buyer - 
    Amount in $ - 
    Rate - 
    [MUST] Crypto Chain -
    """
    lines = text.strip().split('\n')
    data = {}
    
    for line in lines:
        line = line.strip()
        if line.lower().startswith('seller'):
            match = re.search(r'seller\s*-\s*(.+)', line, re.IGNORECASE)
            if match:
                data['seller'] = match.group(1).strip()
        elif line.lower().startswith('buyer'):
            match = re.search(r'buyer\s*-\s*(.+)', line, re.IGNORECASE)
            if match:
                data['buyer'] = match.group(1).strip()
        elif 'amount' in line.lower():
            match = re.search(r'amount.*-\s*(.+)', line, re.IGNORECASE)
            if match:
                data['amount'] = match.group(1).strip()
        elif line.lower().startswith('rate'):
            match = re.search(r'rate\s*-\s*(.+)', line, re.IGNORECASE)
            if match:
                data['rate'] = match.group(1).strip()
        elif 'chain' in line.lower():
            match = re.search(r'chain\s*-\s*(.+)', line, re.IGNORECASE)
            if match:
                data['chain'] = match.group(1).strip()
    
    # Check if all required fields are present
    if all(key in data for key in ['seller', 'buyer', 'amount', 'rate', 'chain']):
        return data
    return None

# ========== MESSAGE HANDLER ==========
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle incoming messages and parse format"""
    text = update.message.text
    parsed = parse_format(text)
    
    if parsed:
        chat_id = update.effective_chat.id
        message_id = update.message.message_id
        
        # Store in database
        try:
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO format_messages (chat_id, message_id, seller, buyer, amount, rate, chain)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (chat_id, message_id) DO UPDATE
                SET seller = EXCLUDED.seller, buyer = EXCLUDED.buyer,
                    amount = EXCLUDED.amount, rate = EXCLUDED.rate, chain = EXCLUDED.chain
            """, (chat_id, message_id, parsed['seller'], parsed['buyer'], 
                  parsed['amount'], parsed['rate'], parsed['chain']))
            conn.commit()
            cur.close()
            conn.close()
            logging.info(f"✅ Parsed and stored format message {message_id} in chat {chat_id}: {parsed}")
        except Exception as e:
            logging.error(f"❌ Error storing format message: {e}")

# ========== /add COMMAND ==========
async def add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin command to create escrow deal from format message"""
    if update.effective_user.id not in ADMINS:
        await update.message.reply_text("❌ You are not authorized to use this command.")
        return

    if len(context.args) != 1:
        await update.message.reply_text("Usage: /add <received_amount>")
        return

    try:
        received_amount = float(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid amount. Please provide a valid number.")
        return

    # Check if this is a reply to another message
    if not update.message.reply_to_message:
        await update.message.reply_text("⚠️ Please reply to a format message when using /add")
        return
    
    chat_id = update.effective_chat.id
    replied_message_id = update.message.reply_to_message.message_id
    
    # Check if the replied message is a stored format message in database
    try:
        conn = get_db_connection()
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""
            SELECT seller, buyer, amount, rate, chain 
            FROM format_messages 
            WHERE chat_id = %s AND message_id = %s
        """, (chat_id, replied_message_id))
        result = cur.fetchone()
        cur.close()
        conn.close()
        
        if not result:
            await update.message.reply_text("⚠️ The message you replied to is not a valid format message.")
            return
        
        data = dict(result)
    except Exception as e:
        logging.error(f"❌ Error fetching format message: {e}")
        await update.message.reply_text("❌ Error retrieving format message.")
        return
    
    last_message_id = replied_message_id
    
    # Generate random deal ID
    deal_id = "DL-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
    
    # Get admin's full name
    admin_name = update.effective_user.full_name or update.effective_user.first_name or "Admin"
    
    # Calculate amount after $2 fee
    final_amount = received_amount - 2.0
    
    # Build escrow message with bold formatting (using HTML for better compatibility)
    # Escape HTML special characters in user-provided data
    seller = html.escape(data['seller'])
    buyer = html.escape(data['buyer'])
    admin_name_escaped = html.escape(admin_name)
    
    escrow_message = (
        f"<b>Escrow Deal</b>\n\n"
        f"<b>ID</b> - {deal_id}\n"
        f"<b>Escrower</b> - {admin_name_escaped}\n"
        f"<b>Seller</b> - {seller}\n"
        f"<b>Buyer</b> - {buyer}\n"
        f"<b>Amount</b> - ${received_amount:.2f}\n"
        f"<b>Total Fees</b> - $2.00\n\n"
        f"<b>${final_amount:.2f} to be released!</b>"
    )
    
    # Reply to the original format message
    sent_message = await context.bot.send_message(
        chat_id=chat_id,
        text=escrow_message,
        reply_to_message_id=last_message_id,
        parse_mode="HTML"
    )
    
    # Store deal information in database
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO deal_messages (chat_id, message_id, deal_id, seller, buyer, received_amount)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (chat_id, message_id) DO UPDATE
            SET deal_id = EXCLUDED.deal_id, seller = EXCLUDED.seller,
                buyer = EXCLUDED.buyer, received_amount = EXCLUDED.received_amount
        """, (chat_id, sent_message.message_id, deal_id, data['seller'], 
              data['buyer'], received_amount))
        conn.commit()
        cur.close()
        conn.close()
        logging.info(f"✅ Deal {deal_id} created and stored for chat {chat_id}")
    except Exception as e:
        logging.error(f"❌ Error storing deal: {e}")

# ========== /close COMMAND ==========
async def close(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin command to close a deal"""
    if update.effective_user.id not in ADMINS:
        await update.message.reply_text("❌ You are not authorized to use this command.")
        return
    
    # Check if this is a reply to another message
    if not update.message.reply_to_message:
        await update.message.reply_text("⚠️ Please reply to a deal message when using /close")
        return
    
    chat_id = update.effective_chat.id
    replied_message_id = update.message.reply_to_message.message_id
    
    # Check if the replied message is a stored deal message in database
    try:
        conn = get_db_connection()
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("""
            SELECT deal_id, seller, buyer, received_amount 
            FROM deal_messages 
            WHERE chat_id = %s AND message_id = %s AND closed_at IS NULL
        """, (chat_id, replied_message_id))
        result = cur.fetchone()
        
        if not result:
            cur.close()
            conn.close()
            await update.message.reply_text("⚠️ The message you replied to is not a valid open deal message.")
            return
        
        deal_data = dict(result)
        
        # Mark deal as closed
        cur.execute("""
            UPDATE deal_messages 
            SET closed_at = CURRENT_TIMESTAMP 
            WHERE chat_id = %s AND message_id = %s
        """, (chat_id, replied_message_id))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        logging.error(f"❌ Error fetching/closing deal: {e}")
        await update.message.reply_text("❌ Error retrieving deal message.")
        return
    
    # Build close message
    # Escape HTML special characters
    buyer = html.escape(deal_data['buyer'])
    seller = html.escape(deal_data['seller'])
    
    close_message = (
        f"✅ <b>Deal</b> <code>{deal_data['deal_id']}</code> <b>has been closed!</b>\n"
        f"~ {buyer} and {seller} are requested to drop the vouch before leaving.\n\n"
        f"<code>Vouch @Exanic for ${deal_data['received_amount']:.2f} deal, safely escrowed.</code>"
    )
    
    # Reply to the deal message
    await context.bot.send_message(
        chat_id=chat_id,
        text=close_message,
        reply_to_message_id=replied_message_id,
        parse_mode="HTML"
    )
    
    logging.info(f"✅ Deal {deal_data['deal_id']} closed in chat {chat_id}")

# ========== /start COMMAND ==========
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /start command in private chats"""
    # Only respond in private chats (DMs)
    if update.effective_chat.type != "private":
        return
    
    # Welcome message with bold formatting
    welcome_text = (
        "<b>Hello, strawHats Manager Welcomes You!</b>\n\n"
        "I am an Escrow Tracker and Logger for strawHats — one of the largest and most trusted escrow platforms on Telegram for Indians."
    )
    
    # Create inline keyboard buttons
    # Row 1: Exanic, Logs, Vouches
    # Row 2: Developer, Close
    keyboard = [
        [
            InlineKeyboardButton("Exanic", url="https://t.me/Exanic"),
            InlineKeyboardButton("Logs", url="https://t.me/Strawhatsescrowlogs"),
            InlineKeyboardButton("Vouches", url="https://t.me/vouchhats")
        ],
        [
            InlineKeyboardButton("Developer", url="https://t.me/Xeborn"),
            InlineKeyboardButton("Close", callback_data="close_welcome")
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    # Send photo with caption and buttons
    with open("welcome_image.jpg", "rb") as photo:
        await update.message.reply_photo(
            photo=photo,
            caption=welcome_text,
            parse_mode="HTML",
            reply_markup=reply_markup
        )

# ========== CALLBACK QUERY HANDLER ==========
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle button callbacks"""
    query = update.callback_query
    await query.answer()
    
    if query.data == "close_welcome":
        # Remove only the buttons, keep the message and image
        await query.edit_message_reply_markup(reply_markup=None)

# ========== MAIN ==========
def main():
    # Initialize database tables
    init_db()
    
    # Build application with optimized settings for instant responses
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .connect_timeout(30.0)
        .read_timeout(30.0)
        .write_timeout(30.0)
        .pool_timeout(30.0)
        .get_updates_connect_timeout(30.0)
        .get_updates_read_timeout(30.0)
        .get_updates_write_timeout(30.0)
        .get_updates_pool_timeout(30.0)
        .build()
    )

    # Add handlers
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("add", add))
    app.add_handler(CommandHandler("close", close))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    print("🤖 Bot is running with optimized settings for instant responses...")
    # Use polling with shorter intervals for faster response
    app.run_polling(poll_interval=0.5, timeout=30, drop_pending_updates=True)

if __name__ == "__main__":
    main()
