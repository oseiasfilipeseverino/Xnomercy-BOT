"""
view_utils.py — base comum pra discord.ui.View com log de erro.

Sem isso, uma excecao dentro do callback de um botao (fora dos try/except ja
colocados nos pontos sensiveis) cai no on_error padrao do discord.py: so
imprime um traceback no console, sem nada visivel pro clicker nem log no
canal configurado. Views que mexem com dinheiro/estado da guild devem herdar
LoggedView em vez de discord.ui.View direto.
"""

import sys

import discord
import database
from discord_utils import SEM_MENCOES, sem_derrubar

# Botão de aprovar/recusar/confiscar que perdeu a corrida para outro clique ou para o site.
JA_RESOLVIDO = '❌ Alguém já resolveu isso antes. Não precisa fazer nada.'


class LoggedView(discord.ui.View):
    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        custom_id = getattr(item, 'custom_id', '?')
        print(f'[{type(self).__name__}] erro no item {custom_id}: {error!r}', file=sys.stderr)
        with sem_derrubar('erro num botão: canal de logs'):
            ch_id = await database.run_db(database.get_config, 'channel_logs')
            if ch_id and interaction.guild:
                ch = interaction.guild.get_channel(int(ch_id))
                if ch:
                    # A mensagem da excecao vai crua pro canal — se ela carregar
                    # um `@everyone` vindo de um dado de fora, o bot pingaria a
                    # guild inteira ao reportar um erro.
                    await ch.send(f'⚠️ Erro em `{type(self).__name__}` (item `{custom_id}`): {error}',
                                  allowed_mentions=SEM_MENCOES)
        with sem_derrubar('erro num botão: resposta'):
            msg = '❌ Ocorreu um erro inesperado. Avise a liderança.'
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)


class LoggedModal(discord.ui.Modal):
    """Formulário com o mesmo tratador: sem ele, um erro no envio deixava a pessoa no "pensando..." e mais nada."""

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await LoggedView.on_error(self, interaction, error, None)
