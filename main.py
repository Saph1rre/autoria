
import asyncio
import os
import sys
import time
import requests
from bs4 import BeautifulSoup
from aiogram import Bot, Dispatcher, executor, types
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton
import psycopg2
from psycopg2.extras import RealDictCursor

# Подключение к PostgreSQL
try:
    conn = psycopg2.connect(
        dbname=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        host=os.getenv("DB_HOST"),
        port=os.getenv("DB_PORT"),
        cursor_factory=RealDictCursor
    )
    cursor = conn.cursor()
except Exception as e:
    print(f"Database connection error: {e}")
    sys.exit(1)

# Создание таблиц
cursor.execute("""
    CREATE TABLE IF NOT EXISTS ads (
        ad_id TEXT PRIMARY KEY,
        title TEXT,
        price REAL,
        link TEXT,
        last_updated TIMESTAMP,
        previous_price REAL
    )
""")
cursor.execute("""
    CREATE TABLE IF NOT EXISTS filters (
        user_id TEXT PRIMARY KEY,
        marka TEXT,
        year_from INTEGER,
        year_to INTEGER,
        price_from REAL,
        price_to REAL
    )
""")
conn.commit()

# Парсинг без Selenium
def parse_autoria(filters):
    try:
        base_url = "https://auto.ria.com/uk/search/"
        params = []
        if filters.get("marka"):
            params.append(f"marka={filters['marka']}")
        if filters.get("year_from"):
            params.append(f"year_from={filters['year_from']}")
        if filters.get("year_to"):
            params.append(f"year_to={filters['year_to']}")
        if filters.get("price_from"):
            params.append(f"price_from={filters['price_from']}")
        if filters.get("price_to"):
            params.append(f"price_to={filters['price_to']}")
        url = f"{base_url}?{'&'.join(params)}"

        headers = {
            "User-Agent": "Mozilla/5.0"
        }
        response = requests.get(url, headers=headers)
        soup = BeautifulSoup(response.text, "html.parser")
        ad_elements = soup.select(".ticket-item")
        ads = []
        for ad in ad_elements:
            ad_id = ad.get("data-advertisement-id")
            title_tag = ad.select_one(".ticket-title")
            price_tag = ad.select_one(".price-ticket")
            link_tag = ad.select_one("a[href]")
            if not all([ad_id, title_tag, price_tag, link_tag]):
                continue
            price_str = price_tag.text.replace(" ", "").replace("$", "").replace(" ", "")
            price = float(price_str) if price_str else 0
            ads.append({
                "ad_id": ad_id,
                "title": title_tag.text.strip(),
                "price": price,
                "link": link_tag["href"]
            })
        return ads
    except Exception as e:
        print(f"Parsing error: {e}")
        return []

# Проверка цен
async def check_price_changes():
    try:
        cursor.execute("SELECT user_id, marka, year_from, year_to, price_from, price_to FROM filters")
        users = cursor.fetchall()
        for user in users:
            filters = {
                "marka": user["marka"],
                "year_from": user["year_from"],
                "year_to": user["year_to"],
                "price_from": user["price_from"],
                "price_to": user["price_to"]
            }
            new_ads = parse_autoria(filters)
            for ad in new_ads:
                ad_id, title, price, link = ad['ad_id'], ad['title'], ad['price'], ad['link']
                cursor.execute("SELECT price FROM ads WHERE ad_id = %s", (ad_id,))
                result = cursor.fetchone()
                if result:
                    old_price = result["price"]
                    if price < old_price:
                        cursor.execute(
                            "UPDATE ads SET price = %s, previous_price = %s, last_updated = NOW() WHERE ad_id = %s",
                            (price, old_price, ad_id)
                        )
                        await notify_price_drop(user["user_id"], ad_id, title, old_price, price, link)
                else:
                    cursor.execute(
                        "INSERT INTO ads (ad_id, title, price, link, last_updated) VALUES (%s, %s, %s, %s, NOW())",
                        (ad_id, title, price, link)
                    )
                conn.commit()
    except Exception as e:
        print(f"Price check error: {e}")

# Telegram-бот
bot = Bot(token=os.getenv("TELEGRAM_BOT_TOKEN"))
dp = Dispatcher(bot)

keyboard = ReplyKeyboardMarkup(resize_keyboard=True)
keyboard.add(KeyboardButton("Set Filters"), KeyboardButton("Show Ads"))

@dp.message_handler(commands=['start'])
async def send_welcome(message: types.Message):
    await message.reply("Welcome to AutoRia Price Tracker! Use /setfilters to configure search.
Example:
/setfilters BMW, 2015-2020, 5000-15000", reply_markup=keyboard)

@dp.message_handler(commands=['setfilters'])
async def set_filters(message: types.Message):
    try:
        filter_input = message.text.replace("/setfilters ", "").split(", ")
        marka = filter_input[0]
        year_from, year_to = map(int, filter_input[1].split("-"))
        price_from, price_to = map(float, filter_input[2].split("-"))
        cursor.execute("""
            INSERT INTO filters (user_id, marka, year_from, year_to, price_from, price_to)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id) DO UPDATE
            SET marka = %s, year_from = %s, year_to = %s, price_from = %s, price_to = %s
        """, (str(message.from_user.id), marka, year_from, year_to, price_from, price_to,
              marka, year_from, year_to, price_from, price_to))
        conn.commit()
        await message.reply("Filters saved! Use /showads to see results.")
    except Exception as e:
        await message.reply(f"Error: {str(e)}. Example: /setfilters BMW, 2015-2020, 5000-20000")

@dp.message_handler(commands=['showads'])
async def show_ads(message: types.Message):
    try:
        cursor.execute("SELECT title, price, link FROM ads")
        ads = cursor.fetchall()
        response = "
".join([f"{ad['title']}: ${ad['price']}\n{ad['link']}" for ad in ads])
        await message.reply(response or "No ads found.")
    except Exception as e:
        await message.reply(f"Error: {str(e)}")

async def notify_price_drop(user_id, ad_id, title, old_price, new_price, link):
    try:
        await bot.send_message(user_id, f"💸 Price dropped for {title}!
Old: ${old_price}\nNew: ${new_price}\n{link}")
    except Exception as e:
        print(f"Notification error: {e}")

async def periodic_check():
    while True:
        await check_price_changes()
        await asyncio.sleep(3600)  # каждый час

if __name__ == "__main__":
    loop = asyncio.get_event_loop()
    loop.create_task(periodic_check())
    executor.start_polling(dp, skip_updates=True)
