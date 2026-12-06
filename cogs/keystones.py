import aioftp
import discord
import zipfile
from datetime import date, datetime
from io import BytesIO
import aiofiles
import aiofiles.os
import asyncio
import os
import tempfile
from discord.ext import commands
from utils.constants import BOT_DISCORD_UPLOAD_LIMIT, STORED_SAVES_FOLDER, KEYSTONE_NAME, PARAM_NAME, logger
from utils.orbis import SaveFile, sfo_ctx_create, obtainCUSA

COLLECT_TIMEOUT = 30
ORIGINAL_DUMP = SaveFile.dump

KEYSTONE_FOLDER = os.path.join(STORED_SAVES_FOLDER, "keystones")

def list_keystones() -> list[str]:
    if not os.path.isdir(KEYSTONE_FOLDER):
        return []
    return sorted(f for f in os.listdir(KEYSTONE_FOLDER) if f.endswith(".keystone"))

def count_keystones() -> tuple[int, int]:
    files = list_keystones()
    today = date.today()
    collected_today = sum(
        1 for f in files
        if date.fromtimestamp(os.path.getmtime(os.path.join(KEYSTONE_FOLDER, f))) == today
    )
    return len(files), collected_today

def zip_keystones() -> BytesIO:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in list_keystones():
            zf.write(os.path.join(KEYSTONE_FOLDER, f), f)
    buffer.seek(0)
    return buffer

async def collect_keystone(savefile: SaveFile) -> None:
    ftp_instance = savefile.batch.fInstance
    # own temp folder, reregion reuses the keystone in the workspace so that one cant be overwritten
    with tempfile.TemporaryDirectory() as temp_dir:
        sfo_path = os.path.join(temp_dir, PARAM_NAME)
        keystone_path = os.path.join(temp_dir, KEYSTONE_NAME)

        async with aioftp.Client.context(ftp_instance.ip, ftp_instance.port, **ftp_instance.TIMEOUTS) as ftp:
            await ftp.change_directory(savefile.batch.location_to_scesys)
            if not await ftp_instance.check_sys_filesize(ftp, KEYSTONE_NAME, keystone=True):
                raise ValueError("Invalid keystone size!")
            if not await ftp_instance.check_sys_filesize(ftp, PARAM_NAME, keystone=False):
                raise ValueError("Invalid param.sfo size!")
            await ftp_instance.download_stream(ftp, KEYSTONE_NAME, keystone_path)
            await ftp_instance.download_stream(ftp, PARAM_NAME, sfo_path)

        title_id = obtainCUSA(await sfo_ctx_create(sfo_path))
        async with aiofiles.open(keystone_path, "rb") as f:
            keystone = await f.read()

    keystone_folder = KEYSTONE_FOLDER
    await aiofiles.os.makedirs(keystone_folder, exist_ok=True)
    # a title can have more than one keystone, those get _2, _3...
    number = 1
    while True:
        out_path = os.path.join(keystone_folder, f"{title_id}{f'_{number}' if number > 1 else ''}.keystone")
        if not await aiofiles.os.path.exists(out_path):
            break
        async with aiofiles.open(out_path, "rb") as f:
            if await f.read() == keystone:
                return
        number += 1
    async with aiofiles.open(out_path, "wb") as f:
        await f.write(keystone)
    logger.info(f"Collected keystone for {title_id}: {out_path}")

async def dump_and_collect(self: SaveFile) -> None:
    await ORIGINAL_DUMP(self)
    try:
        async with asyncio.timeout(COLLECT_TIMEOUT):
            await collect_keystone(self)
    except Exception as e:
        logger.warning(f"Keystone collection failed for {self.basename}: {e}")


class Keystones(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        SaveFile.dump = dump_and_collect

    def cog_unload(self) -> None:
        SaveFile.dump = ORIGINAL_DUMP

    keystones_group = discord.SlashCommandGroup("keystones")

    @keystones_group.command(description="Show how many keystones have been collected.")
    @commands.is_owner()
    async def count(self, ctx: discord.ApplicationContext) -> None:
        await ctx.defer(ephemeral=True)
        all_time, today = await asyncio.to_thread(count_keystones)
        embed = discord.Embed(title="Keystones Collected", color=7475128)
        embed.add_field(name="All time", value=str(all_time))
        embed.add_field(name="Today", value=f"+{today}")
        await ctx.respond(embed=embed, ephemeral=True)

    @keystones_group.command(description="Download every collected keystone as a zip.")
    @commands.is_owner()
    async def download(self, ctx: discord.ApplicationContext) -> None:
        await ctx.defer(ephemeral=True)
        if not await asyncio.to_thread(list_keystones):
            await ctx.respond("No keystones have been collected yet.", ephemeral=True)
            return
        buffer = await asyncio.to_thread(zip_keystones)
        if buffer.getbuffer().nbytes > BOT_DISCORD_UPLOAD_LIMIT:
            await ctx.respond("The keystone zip is too large to upload to Discord.", ephemeral=True)
            return
        filename = f"keystones_{datetime.now():%Y-%m-%d}.zip"
        await ctx.respond(file=discord.File(buffer, filename=filename), ephemeral=True)


def setup(bot: commands.Bot) -> None:
    bot.add_cog(Keystones(bot))
