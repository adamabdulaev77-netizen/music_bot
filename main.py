import os
import sys
import time
import json
import logging
import threading
import re
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple

import telebot
from telebot import types, apihelper
import yt_dlp
from flask import Flask, jsonify

# =====================================================================
# 🟩 РАЗДЕЛ 1: СИСТЕМНОЕ ЛОГИРОВАНИЕ
# =====================================================================
class BotLogFormatter(logging.Formatter):
    grey = "\x1b[38;20m"
    yellow = "\x1b[33;20m"
    red = "\x1b[31;20m"
    bold_red = "\x1b[31;1m"
    reset = "\x1b[0m"
    green = "\x1b[32;20m"
    format_str = "%(asctime)s - [%(levelname)s] - %(threadName)s - %(filename)s:%(lineno)d - %(message)s"

    FORMATS = {
        logging.DEBUG: grey + format_str + reset,
        logging.INFO: green + format_str + reset,
        logging.WARNING: yellow + format_str + reset,
        logging.ERROR: red + format_str + reset,
        logging.CRITICAL: bold_red + format_str + reset
    }

    def format(self, record):
        log_fmt = self.FORMATS.get(record.levelno)
        formatter = logging.Formatter(log_fmt, datefmt='%Y-%m-%d %H:%M:%S')
        return formatter.format(record)

def setup_advanced_logging() -> logging.Logger:
    logger_instance = logging.getLogger("MusicCoreLogger")
    logger_instance.setLevel(logging.INFO)
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(BotLogFormatter())
    logger_instance.addHandler(stdout_handler)
    return logger_instance

logger = setup_advanced_logging()

# =====================================================================
# 🟩 РАЗДЕЛ 2: ГЛОБАЛЬНАЯ КОНФИГУРАЦИЯ СИСТЕМЫ
# =====================================================================
class AppConfig:
    BOT_TOKEN: str = os.environ.get("R_BOT_TOKEN", "").strip()
    PROXY: str = os.environ.get("GLOBAL_PROXY", "").strip()
    
    CHANNEL_URL: str = "https://t.me/Svobodniy_Channel"
    CHANNEL_ID: str = "@Svobodniy_Channel"
    DEVELOPER_TAG: str = "@strannikwq"
    
    DYNAMIC_CACHE_DB: str = "music_production_cache.json"
    STORAGE_DIR: str = "downloads_payload"
    VIDEO_LOGO_FILE: str = "logo.mp4"
    
    MAX_SEARCH_RESULTS: int = 6
    MAX_FILE_SIZE_MB: int = 49
    NETWORK_TIMEOUT_SEC: int = 90

# =====================================================================
# 🟩 РАЗДЕЛ 3: ПОТОКОБЕЗОПАСНАЯ КЭШ-БД
# =====================================================================
class LocalCacheEngine:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self.lock = threading.Lock()
        self._initialize_storage()

    def _initialize_storage(self) -> None:
        with self.lock:
            if not os.path.exists(self.db_path):
                self._write_raw_structure({"cache_registry": {}, "system_metrics": {"total_queries": 0}})
                return
            try:
                with open(self.db_path, "r", encoding="utf-8") as f:
                    json.load(f)
            except:
                self._write_raw_structure({"cache_registry": {}, "system_metrics": {"total_queries": 0}})

    def _write_raw_structure(self, data: dict) -> None:
        try:
            with open(self.db_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=4)
        except IOError as e:
            logger.error(f"Ошибка записи БД: {e}")

    def fetch_track(self, track_id: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            try:
                with open(self.db_path, "r", encoding="utf-8") as f:
                    db = json.load(f)
                return db.get("cache_registry", {}).get(track_id, None)
            except:
                return None

    def commit_track(self, track_id: str, file_id: str, title: str, performer: str) -> None:
        with self.lock:
            try:
                with open(self.db_path, "r", encoding="utf-8") as f:
                    db = json.load(f)
                db["cache_registry"][str(track_id)] = {
                    "file_id": file_id,
                    "title": title,
                    "performer": performer,
                    "injected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                }
                db["system_metrics"]["total_queries"] += 1
                self._write_raw_structure(db)
            except Exception as e:
                logger.error(f"Ошибка сохранения в кэш: {e}")

cache_engine = LocalCacheEngine(AppConfig.DYNAMIC_CACHE_DB)

# =====================================================================
# 🟩 РАЗДЕЛ 4: ДВИЖОК СКАЧИВАНИЯ (ОБЛАКО SOUNDCLOUD)
# =====================================================================
class SoundCloudExtractor:
    """Новое ядро, работающее через альтернативные источники без блокировок."""
    
    @staticmethod
    def get_extractor_options() -> dict:
        return {
            'format': 'bestaudio',
            'noplaylist': True,
            'quiet': True,
            'no_warnings': True,
            'source_address': '0.0.0.0',
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'Accept-Language': 'ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7',
            },
            'retries': 3
        }

    @classmethod
    def search_tracks(cls, query: str) -> List[Dict[str, Any]]:
        clean_query = query.strip()
        logger.info(f"🎵 [SOUNDCLOUD-SEARCH] Поиск трека: '{clean_query}'")
        
        ydl_opts = cls.get_extractor_options()
        compiled_results = []
        
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                # Используем scsearch (SoundCloud Search) вместо лагающего Ютуба
                search_string = f"scsearch{AppConfig.MAX_SEARCH_RESULTS}:{clean_query}"
                extraction_data = ydl.extract_info(search_string, download=False)
                
                if not extraction_data or 'entries' not in extraction_data:
                    return []
                
                for entry in extraction_data['entries']:
                    if not entry: continue
                    
                    track_id = entry.get('id')
                    raw_title = entry.get('title', 'Неизвестный трек')
                    uploader = entry.get('uploader', 'Неизвестный артист')
                    duration = int(entry.get('duration', 0))
                    
                    # Если SoundCloud вернул длительность в миллисекундах, переводим в секунды
                    if duration > 10000:
                        duration = duration // 1000
                    
                    if " - " in raw_title:
                        performer, title = raw_title.split(" - ", 1)
                    elif " — " in raw_title:
                        performer, title = raw_title.split(" — ", 1)
                    else:
                        performer, title = uploader, raw_title
                    
                    # Генерация безопасного ID на случай странных символов
                    safe_id = hashlib.md5(str(track_id).encode()).hexdigest()[:12]
                    
                    compiled_results.append({
                        "id": safe_id,
                        "url": entry.get('webpage_url'),
                        "title": title.strip(),
                        "performer": performer.strip(),
                        "duration": duration
                    })
            return compiled_results
        except Exception as e:
            logger.error(f"❌ Ошибка поиска в SoundCloud: {e}")
            return []

    @classmethod
    def download_track(cls, track_url: str, safe_id: str) -> Optional[Dict[str, Any]]:
        if not os.path.exists(AppConfig.STORAGE_DIR):
            os.makedirs(AppConfig.STORAGE_DIR)
            
        file_template = os.path.join(AppConfig.STORAGE_DIR, f"{safe_id}.%(ext)s")
        ydl_opts = cls.get_extractor_options()
        ydl_opts['outtmpl'] = file_template
        
        logger.info(f"📥 [DOWNLOAD] Закачка потока: {track_url}")
        
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                metadata = ydl.extract_info(track_url, download=True)
                extension = metadata.get('ext', 'mp3')
                final_path = os.path.join(AppConfig.STORAGE_DIR, f"{safe_id}.{extension}")
                
                if not os.path.exists(final_path):
                    return None
                    
                raw_title = metadata.get('title', 'Unknown')
                uploader = metadata.get('uploader', 'Artist')
                duration = int(metadata.get('duration', 0))
                if duration > 10000: duration = duration // 1000
                
                performer, title = raw_title.split(" - ", 1) if " - " in raw_title else (uploader, raw_title)
                
                return {
                    "file_path": final_path,
                    "title": title.strip(),
                    "performer": performer.strip(),
                    "duration": duration,
                    "size_bytes": os.path.getsize(final_path)
                }
        except Exception as e:
            logger.error(f"❌ Ошибка скачивания файла: {e}")
            return None

import hashlib

# =====================================================================
# 🟩 РАЗДЕЛ 5: ИНИЦИАЛИЗАЦИЯ ТЕЛЕГРАМ БОТА
# =====================================================================
def initialize_telegram_pool() -> telebot.TeleBot:
    if AppConfig.PROXY:
        apihelper.proxy = {'https': AppConfig.PROXY, 'http': AppConfig.PROXY}
    apihelper.CONNECT_TIMEOUT = AppConfig.NETWORK_TIMEOUT_SEC
    apihelper.READ_TIMEOUT = AppConfig.NETWORK_TIMEOUT_SEC
    try:
        compiled_bot = telebot.TeleBot(token=AppConfig.BOT_TOKEN, threaded=True, num_threads=4)
        logger.info(f"🤖 Бот @{compiled_bot.get_me().username} успешно подключен!")
        return compiled_bot
    except Exception as e:
        logger.critical(f"❌ Критическая ошибка авторизации ТГ: {e}")
        sys.exit(1)

bot = initialize_telegram_pool()

# Временное хранилище ссылок для кнопок, чтобы не передавать длинные URL в callback_data
url_routing_table = {}

# =====================================================================
# 🟩 РАЗДЕЛ 6: ПРОВЕРКА ПОДПИСКИ
# =====================================================================
class SubscriptionGuard:
    @staticmethod
    def check_user_access(user_id: int) -> bool:
        try:
            chat_member = bot.get_chat_member(AppConfig.CHANNEL_ID, user_id)
            return chat_member.status in ['member', 'administrator', 'creator']
        except Exception as e:
            logger.error(f"Ошибка проверки подписки: {e}")
            return True

    @staticmethod
    def deploy_restriction_card(chat_id: int) -> None:
        inline_markup = types.InlineKeyboardMarkup(row_width=1)
        inline_markup.add(
            types.InlineKeyboardButton(text="📢 Подписаться на официальный канал", url=AppConfig.CHANNEL_URL),
            types.InlineKeyboardButton(text="✅ Проверить подписку", callback_data="verify_subscription_payload")
        )
        restriction_message = (
            "🔒 <b>ДОСТУП ОГРАНИЧЕН!</b>\n\n"
            "Чтобы скачивать музыку через бота, станьте участником нашего канала:\n"
            f"👉 {AppConfig.CHANNEL_URL}\n\n"
            "После подписки нажмите кнопку ниже! 👇"
        )
        bot.send_message(chat_id, restriction_message, reply_markup=inline_markup, parse_mode="HTML")

# =====================================================================
# 🟩 РАЗДЕЛ 7: ХЕНДЛЕРЫ ТЕЛЕГРАМ ТРАФИКА
# =====================================================================
@bot.message_handler(commands=['start', 'help'])
def system_command_router(message: types.Message):
    if not SubscriptionGuard.check_user_access(message.from_user.id):
        SubscriptionGuard.deploy_restriction_card(message.chat.id)
        return

    welcome_caption = (
        f"🔥 <b>ДОБРО ПОЖАЛОВАТЬ В ОБНОВЛЕННЫЙ MUSIC BOT, {message.from_user.first_name.upper()}!</b> 🔥\n\n"
        f"Мы перешли на скоростные и стабильные альтернативные сервера SoundCloud!\n"
        f"Теперь поиск работает без сбоев, капч и блокировок.\n\n"
        f"<b>Просто напиши название трека или имя артиста! 👇</b>"
    )
    
    if os.path.exists(AppConfig.VIDEO_LOGO_FILE):
        try:
            with open(AppConfig.VIDEO_LOGO_FILE, 'rb') as video_stream:
                bot.send_video(chat_id=message.chat.id, video=video_stream, caption=welcome_caption, parse_mode="HTML")
                return
        except: pass
    bot.send_message(message.chat.id, welcome_caption, parse_mode="HTML")

@bot.message_handler(func=lambda message: True)
def text_search_orchestrator(message: types.Message):
    if not SubscriptionGuard.check_user_access(message.from_user.id):
        SubscriptionGuard.deploy_restriction_card(message.chat.id)
        return
        
    search_query = message.text.strip()
    if len(search_query) < 2: return
        
    status_msg = bot.reply_to(message, "🔍 <b>Сканирую базы данных SoundCloud...</b>", parse_mode="HTML")
    bot.send_chat_action(message.chat.id, 'typing')
    
    search_results = SoundCloudExtractor.search_tracks(search_query)
    
    if not search_results:
        bot.edit_message_text(chat_id=message.chat.id, message_id=status_msg.message_id, text="❌ Ничего не найдено. Попробуйте изменить запрос.")
        return
        
    inline_keyboard = types.InlineKeyboardMarkup(row_width=1)
    
    global url_routing_table
    for idx, track in enumerate(search_results, 1):
        formatted_duration = f"{track['duration'] // 60}:{track['duration'] % 60:02d}"
        button_text = f"{idx}. {track['performer']} — {track['title']} [{formatted_duration}]"
        if len(button_text) > 58: button_text = button_text[:55] + "..."
            
        # Сохраняем линк во временную таблицу
        url_routing_table[track['id']] = track['url']
        
        inline_keyboard.add(
            types.InlineKeyboardButton(text=button_text, callback_data=f"sc_dl_{track['id']}")
        )
        
    bot.delete_message(message.chat.id, status_msg.message_id)
    bot.send_message(message.chat.id, f"🎯 <b>Вот что я нашёл в облаке:</b>", reply_markup=inline_keyboard, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: True)
def global_callback_router(call: types.CallbackQuery):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    
    if call.data == "verify_subscription_payload":
        if SubscriptionGuard.check_user_access(user_id):
            bot.answer_callback_query(call.id, text="🎉 Доступ открыт!")
            try: bot.delete_message(chat_id, call.message.message_id)
            except: pass
            bot.send_message(chat_id, "🚀 Введите название песни для поиска!", parse_mode="HTML")
        else:
            bot.answer_callback_query(call.id, text="❌ Вы всё еще не подписались!", show_alert=True)
        return

    if call.data.startswith("sc_dl_"):
        track_id = call.data.replace("sc_dl_", "")
        track_url = url_routing_table.get(track_id)
        
        if not track_url:
            bot.answer_callback_query(call.id, text="⚠️ Ошибка сессии поиска. Повторите запрос.")
            return
            
        bot.answer_callback_query(call.id, text="Скачиваю аудио...")
        progress_card = bot.send_message(chat_id, "⏳ <b>Загрузка аудиопотока из SoundCloud...</b>", parse_mode="HTML")
        bot.send_chat_action(chat_id, 'upload_voice')
        
        # Проверка кэша ТГ
        cache_hit = cache_engine.fetch_track(track_id)
        if cache_hit:
            try:
                bot.send_audio(
                    chat_id=chat_id,
                    audio=cache_hit["file_id"],
                    title=cache_hit["title"],
                    performer=cache_hit["performer"],
                    caption=f"✨ Бот: {AppConfig.DEVELOPER_TAG}"
                )
                bot.delete_message(chat_id, progress_card.message_id)
                return
            except: pass

        # Закачка
        download_payload = SoundCloudExtractor.download_track(track_url, track_id)
        
        if not download_payload:
            bot.edit_message_text(chat_id=chat_id, message_id=progress_card.message_id, text="❌ Не удалось загрузить данный трек.")
            return
            
        # Лимит размера
        if (download_payload["size_bytes"] / (1024*1024)) > AppConfig.MAX_FILE_SIZE_MB:
            bot.edit_message_text(chat_id=chat_id, message_id=progress_card.message_id, text="⚠️ Файл слишком тяжёлый для Telegram.")
            if os.path.exists(download_payload["file_path"]): os.remove(download_payload["file_path"])
            return

        # Отправка
        try:
            bot.edit_message_text(chat_id=chat_id, message_id=progress_card.message_id, text="🚀 <b>Заливка трека в Telegram...</b>", parse_mode="HTML")
            with open(download_payload["file_path"], 'rb') as audio_binary:
                tg_meta = bot.send_audio(
                    chat_id=chat_id,
                    audio=audio_binary,
                    title=download_payload["title"],
                    performer=download_payload["performer"],
                    duration=download_payload["duration"],
                    caption=f"🎵 Источник: SoundCloud\n🔥 Бот: {AppConfig.DEVELOPER_TAG}"
                )
            cache_engine.commit_track(track_id, tg_meta.audio.file_id, download_payload["title"], download_payload["performer"])
            bot.delete_message(chat_id, progress_card.message_id)
        except Exception as e:
            logger.error(f"Ошибка отправки: {e}")
        finally:
            if os.path.exists(download_payload["file_path"]):
                try: os.remove(download_payload["file_path"])
                except: pass

# =====================================================================
# 🟩 РАЗДЕЛ 8: ВЕБ-СЕРВЕР FLASK
# =====================================================================
flask_app = Flask(__name__)

@flask_app.route('/')
def root_index_ping():
    return "<h1>SoundCloud Core Engine is Online 24/7.</h1>", 200

def execution_web_server_thread():
    port = int(os.environ.get("PORT", 10000))
    flask_app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)

if __name__ == "__main__":
    logger.info("=======================================================")
    logger.info("🚀 СТАРТ СТАБИЛЬНОЙ ВЕРСИИ MUSIC BOT НА SOUNDCLOUD")
    logger.info("=======================================================")
    
    web_thread = threading.Thread(target=execution_web_server_thread, name="FlaskWebThread")
    web_thread.daemon = True
    web_thread.start()
    
    logger.info("🔥 Новое стабильное ядро слушает Telegram...")
    while True:
        try:
            bot.infinity_polling(timeout=50, long_polling_timeout=30)
        except Exception as e:
            logger.error(f"Сбой пуллинга: {e}")
            time.sleep(5)