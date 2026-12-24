"""Channel visibility checks shared by public Discord search results."""

import discord


def can_read_history(channel: discord.abc.GuildChannel, member: discord.Member | discord.Role) -> bool:
    permissions = channel.permissions_for(member)
    return permissions.view_channel and permissions.read_message_history


def history_is_public(guild: discord.Guild, channel: discord.abc.GuildChannel) -> bool:
    if not can_read_history(channel, guild.default_role):
        return False
    # @everyone can have access while a role or individual member is denied.
    for source in (channel, channel.category):
        if source is None:
            continue
        for overwrite in source.overwrites.values():
            _allowed, denied = overwrite.pair()
            if denied.view_channel or denied.read_message_history:
                return False
    return True
