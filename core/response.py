import logging
import discord

logger = logging.getLogger("ButaiDCBot.Response")

class SafeResponse:
    @staticmethod
    async def send(
        interaction: discord.Interaction,
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
        ephemeral: bool = True
    ) -> None:
        kwargs = {"ephemeral": ephemeral}
        if content is not None:
            kwargs["content"] = content
        if embed is not None:
            kwargs["embed"] = embed
        if view is not None:
            kwargs["view"] = view

        try:
            if interaction.response.is_done():
                await interaction.followup.send(**kwargs)
            else:
                await interaction.response.send_message(**kwargs)
        except discord.NotFound:
            logger.warning(f"⚠️ 互動已超時失效: {interaction.id}")
        except discord.HTTPException as e:
            logger.error(f"❌ 發送互動回應失敗: {e}")

    @staticmethod
    async def safe_dm(
        user: discord.User | discord.Member,
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
        return_status: bool = False
    ) -> bool | str:
        try:
            await user.send(content=content, embed=embed)
            return "SENT" if return_status else True
        except discord.Forbidden:
            return "FORBIDDEN" if return_status else False
        except discord.HTTPException as e:
            logger.warning(f"⚠️ 私信發送受限 ({user.id}): {e}")
            return "TRANSIENT" if return_status else False
