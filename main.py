import os
import re
import logging
from typing import Optional

import httpx
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import FSInputFile
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

# Configuration
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN not found in environment variables!")

# Telegram file size limit (50 MB)
MAX_FILE_SIZE = 50 * 1024 * 1024

# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Initialize bot and dispatcher
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Kazakh messages
MESSAGES = {
    "start": "Сәлем! TikTok, Instagram, YouTube видео жүктеу үшін сілтемені жіберіңіз.",
    "processing": "Жүктеп жатырмын, күте тұрыңыз...",
    "success": "Дайын! ✅",
    "error": "Қате кетті. Сілтемені тексеріңіз немесе кейінірек қайталаңыз.",
    "invalid_url": "Бұл сілтеме дұрыс емес сияқты.",
    "file_too_large": "Файл тым үлкен (50 МБ-тан асады). Telegram арқылы жіберу мүмкін емес.",
}

# URL pattern for validation
URL_PATTERN = re.compile(
    r'https?://(?:www\.)?(?:tiktok\.com|instagram\.com|youtube\.com|youtu\.be|twitter\.com|x\.com|pinterest\.com|facebook\.com|snapchat\.com)/[^\s]+',
    re.IGNORECASE
)


def is_valid_url(url: str) -> bool:
    """Check if the URL is valid and from a supported platform."""
    return bool(URL_PATTERN.match(url))


async def download_with_cobalt(session: httpx.AsyncClient, url: str) -> Optional[str]:
    """
    Try to download video using Cobalt API.
    Returns direct video URL or None if failed.
    """
    try:
        response = await session.post(
            "https://api.cobalt.tools/api/json",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json"
            },
            json={"url": url},
            timeout=30.0
        )
        response.raise_for_status()
        data = response.json()
        
        # Cobalt returns 'url' field with direct video link
        if data.get("url"):
            logger.info(f"Cobalt succeeded for URL: {url}")
            return data["url"]
        
        # Some responses might have 'picker' for multiple videos
        if data.get("picker"):
            picker = data["picker"]
            if isinstance(picker, list) and len(picker) > 0:
                # Get first video URL from picker
                first_item = picker[0]
                if isinstance(first_item, dict) and first_item.get("url"):
                    logger.info(f"Cobalt succeeded with picker for URL: {url}")
                    return first_item["url"]
                elif isinstance(first_item, str):
                    logger.info(f"Cobalt succeeded with picker (string) for URL: {url}")
                    return first_item
        
        logger.warning(f"Cobalt returned no URL for: {url}, response: {data}")
        return None
        
    except Exception as e:
        logger.error(f"Cobalt API error for {url}: {e}")
        return None


async def download_with_tikwm(session: httpx.AsyncClient, url: str) -> Optional[str]:
    """
    Fallback: Try TikWM API for TikTok videos.
    Returns direct video URL or None if failed.
    """
    if "tiktok.com" not in url.lower():
        return None
    
    try:
        response = await session.get(
            f"https://www.tikwm.com/api/",
            params={"url": url},
            timeout=30.0
        )
        response.raise_for_status()
        data = response.json()
        
        if data.get("code") == 0 and data.get("data", {}).get("play"):
            logger.info(f"TikWM succeeded for URL: {url}")
            return data["data"]["play"]
        
        logger.warning(f"TikWM returned no video for: {url}")
        return None
        
    except Exception as e:
        logger.error(f"TikWM API error for {url}: {e}")
        return None


async def get_video_url(url: str) -> Optional[str]:
    """
    Try multiple APIs to get direct video URL.
    Order: Cobalt -> TikWM (for TikTok) -> None
    """
    async with httpx.AsyncClient(
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    ) as session:
        # Try Cobalt first (primary)
        video_url = await download_with_cobalt(session, url)
        if video_url:
            return video_url
        
        # Try TikWM for TikTok URLs
        video_url = await download_with_tikwm(session, url)
        if video_url:
            return video_url
        
        return None


async def download_video_file(video_url: str) -> tuple[Optional[bytes], int]:
    """
    Download video file from URL.
    Returns (file_bytes, status_code) where status_code is:
    - 200: Success
    - 413: File too large
    - 500: Download error
    """
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            timeout=60.0,
            follow_redirects=True
        ) as session:
            # First, get file size from headers
            head_response = await session.head(video_url)
            content_length = head_response.headers.get("content-length")
            
            if content_length and int(content_length) > MAX_FILE_SIZE:
                logger.warning(f"File too large: {content_length} bytes")
                return None, 413
            
            # Download the file
            response = await session.get(video_url)
            response.raise_for_status()
            
            content_length = len(response.content)
            if content_length > MAX_FILE_SIZE:
                logger.warning(f"File too large after download: {content_length} bytes")
                return None, 413
            
            logger.info(f"Downloaded video: {content_length} bytes")
            return response.content, 200
            
    except httpx.HTTPError as e:
        logger.error(f"HTTP error downloading video: {e}")
        return None, 500
    except Exception as e:
        logger.error(f"Error downloading video: {e}")
        return None, 500


@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    """Handle /start command."""
    await message.answer(MESSAGES["start"])


@dp.message()
async def handle_message(message: types.Message):
    """Handle incoming messages (URLs)."""
    text = message.text
    if not text:
        return
    
    # Check if message contains a URL
    if not is_valid_url(text):
        await message.answer(MESSAGES["invalid_url"])
        return
    
    # Send processing message
    status_message = await message.answer(MESSAGES["processing"])
    
    try:
        # Get video URL from API
        video_url = await get_video_url(text)
        
        if not video_url:
            await status_message.edit_text(MESSAGES["error"])
            return
        
        # Download video file
        video_bytes, status_code = await download_video_file(video_url)
        
        if status_code == 413:
            await status_message.edit_text(MESSAGES["file_too_large"])
            return
        
        if status_code != 200 or not video_bytes:
            await status_message.edit_text(MESSAGES["error"])
            return
        
        # Send video to user
        await bot.send_video(
            chat_id=message.chat.id,
            video=video_bytes,
            caption=MESSAGES["success"],
            reply_to_message_id=message.message_id
        )
        
        # Delete processing message
        await status_message.delete()
        
    except Exception as e:
        logger.error(f"Error handling message: {e}")
        try:
            await status_message.edit_text(MESSAGES["error"])
        except:
            await message.answer(MESSAGES["error"])


async def main():
    """Main function to run the bot."""
    logger.info("Starting bot...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
