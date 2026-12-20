"""
cogs/members.py — Detecção de saída de membros + confisco de saldo
"""

import cores
import discord
import sys
from discord.ext import commands

import database
from permissions import is_financial
from view_utils import LoggedView
from discord_utils import log_channel


def fmt(v: float) -> str:
    return f'{v:,.0f}'


async def _log(guild, message: str):
    # Ver discord_utils.log_channel — texto de log nunca pinga ninguem.
    await log_channel(guild, message)


class ConfiscarView(LoggedView):
    """View dinâmica por departure_id — custom_id embute o id, então sobrevive a
    restart do bot desde que seja re-registrada (ver on_ready abaixo). Antes, o
    custom_id era fixo e a View era registrada com dados vazios no restart —
    clicar em Confiscar em QUALQUER mensagem antiga de saída (de qualquer membro)
    caía nessa instância fantasma e reportava 'saldo já zerado' sem confiscar nada."""
    def __init__(self, departure_id: int):
        super().__init__(timeout=None)
        self.departure_id = departure_id

        confiscar = discord.ui.Button(label='💰 Confiscar Saldo', style=discord.ButtonStyle.danger,
                                       custom_id=f'xnm:confiscar:{departure_id}')
        cancelar = discord.ui.Button(label='❌ Cancelar', style=discord.ButtonStyle.secondary,
                                      custom_id=f'xnm:cancelar_confisco:{departure_id}')
        confiscar.callback = self._confiscar
        cancelar.callback = self._cancelar
        self.add_item(confiscar)
        self.add_item(cancelar)

    async def _confiscar(self, interaction: discord.Interaction):
        # defer antes de tudo: as consultas abaixo passam pelo run_db (nao
        # travam o bot), mas ainda demoram — e o Discord desiste da interacao
        # em 3s. Sem isto a pessoa fica no "..." e a resposta nunca chega.
        # Deferido, todo envio daqui pra frente e' followup.
        await interaction.response.defer(ephemeral=True)
        if not is_financial(interaction.user):
            await interaction.followup.send('❌ Apenas Líder ou Vice Líder podem confiscar.', ephemeral=True)
            return

        dep = await database.run_db(database.get_member_departure, self.departure_id)
        if not dep:
            await interaction.followup.send('❌ Registro não encontrado.', ephemeral=True)
            return
        if dep['status'] != 'pending':
            await interaction.followup.send('❌ Já processado.', ephemeral=True)
            return

        # Voltou pro servidor depois do aviso: confiscar agora levaria prata de
        # um membro ativo. A liderança decide (Cancelar) em vez de um clique
        # num aviso antigo resolver sozinho (B-09).
        if interaction.guild and interaction.guild.get_member(int(dep['discord_id'])):
            await interaction.followup.send(
                f'⚠️ **{dep["username"]}** voltou ao servidor. Nada foi confiscado — '
                'se for o caso, use **Cancelar** neste aviso.', ephemeral=True)
            return

        # Uma transação só: marca o aviso, tira no máximo o saldo do aviso e
        # grava o extrato (ver database.confiscar_saida). Antes eram dois passos
        # com commit cada, e uma falha no segundo deixava "Já processado" sem a
        # prata sair. Também evita dois Líderes confiscando em dobro.
        try:
            balance = await database.run_db(database.confiscar_saida, self.departure_id,
                                            interaction.user.display_name)
        except Exception as e:
            print(f'[members] confisco {self.departure_id} falhou: {e!r}', file=sys.stderr)
            await interaction.followup.send(
                '❌ Falha no banco: nada foi confiscado. Pode clicar de novo.', ephemeral=True)
            return
        if balance is None:
            await interaction.followup.send('❌ Já processado por outra pessoa.', ephemeral=True)
            return

        try:
            embed = interaction.message.embeds[0]
            embed.color = cores.VERMELHO
            if balance > 0:
                embed.add_field(name='✅ Ação Executada', value=f'Saldo confiscado por **{interaction.user.display_name}**', inline=False)
            else:
                embed.add_field(name='ℹ️ Ação Executada', value=f'Saldo já estava zerado (verificado por **{interaction.user.display_name}**)', inline=False)
            for item in self.children:
                item.disabled = True
            await interaction.message.edit(embed=embed, view=self)
        except Exception as e:
            print(f'[members] erro ao editar mensagem de confisco {self.departure_id}: {e}', file=sys.stderr)

        if balance > 0:
            await _log(interaction.guild,
                f'💰 **{interaction.user.display_name}** confiscou **{fmt(balance)} prata** de **{dep["username"]}** (saiu do servidor)')

        try:
            if balance > 0:
                await interaction.followup.send(f'✅ **{fmt(balance)} prata** confiscados com sucesso!', ephemeral=True)
            else:
                await interaction.followup.send('ℹ️ Saldo já está zerado.', ephemeral=True)
        except Exception:
            pass

    async def _cancelar(self, interaction: discord.Interaction):
        # defer antes de tudo: as consultas abaixo passam pelo run_db (nao
        # travam o bot), mas ainda demoram — e o Discord desiste da interacao
        # em 3s. Sem isto a pessoa fica no "..." e a resposta nunca chega.
        # Deferido, todo envio daqui pra frente e' followup.
        await interaction.response.defer(ephemeral=True)
        if not is_financial(interaction.user):
            await interaction.followup.send('❌ Apenas Líder ou Vice Líder.', ephemeral=True)
            return

        dep = await database.run_db(database.get_member_departure, self.departure_id)
        if not dep:
            await interaction.followup.send('❌ Registro não encontrado.', ephemeral=True)
            return
        if dep['status'] != 'pending':
            await interaction.followup.send('❌ Já processado.', ephemeral=True)
            return

        if not await database.run_db(database.resolve_member_departure, self.departure_id, 'cancelled'):
            await interaction.followup.send('❌ Já processado por outra pessoa.', ephemeral=True)
            return

        try:
            embed = interaction.message.embeds[0]
            embed.add_field(name='❌ Ação Cancelada', value=f'Cancelado por **{interaction.user.display_name}**', inline=False)
            for item in self.children:
                item.disabled = True
            await interaction.message.edit(embed=embed, view=self)
        except Exception as e:
            print(f'[members] erro ao editar mensagem de cancelamento {self.departure_id}: {e}', file=sys.stderr)

        try:
            await interaction.followup.send('❌ Confisco cancelado.', ephemeral=True)
        except Exception:
            pass


class MembersCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_ready(self):
        try:
            pending = await database.run_db(database.get_pending_member_departures)
            for dep in pending:
                self.bot.add_view(ConfiscarView(dep['id']))
            print(f'[members] {len(pending)} view(s) de confisco restaurada(s)')
        except Exception as e:
            print(f'[members] erro ao restaurar views de confisco: {e}', file=sys.stderr)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        # Falha aqui NÃO pode virar "saldo zero e segue o baile": era assim que
        # uma saída com prata passava batida, sem aviso e sem log. Se o banco
        # falhar, avisa a liderança pra conferirem na mão.
        try:
            balance = await database.run_db(database.get_player_balance, str(member.id))
        except Exception as e:
            print(f'[members] ERRO ao ler saldo de {member.display_name} na saida: {e!r}', file=sys.stderr)
            await _log(member.guild,
                       f'⚠️ **{member.display_name}** saiu do servidor, mas nao consegui '
                       f'consultar o saldo dele (falha no banco). **Confiram na mao** — '
                       f'se tinha prata, o confisco NAO foi aberto.')
            return

        if balance <= 0:
            return

        ch_id = await database.run_db(database.get_config, 'channel_saidas_membros')
        if not ch_id:
            return
        ch = member.guild.get_channel(int(ch_id))
        if not ch:
            return

        departure_id = await database.run_db(database.create_member_departure, str(member.id), member.display_name, balance)

        embed = discord.Embed(
            title='⚠️ Membro Saiu com Saldo Positivo',
            color=cores.AMBAR
        )
        embed.add_field(name='Membro',     value=f'{member.display_name} (@{member.name})', inline=True)
        embed.add_field(name='💰 Saldo',   value=f'{fmt(balance)} prata',                   inline=True)
        embed.add_field(
            name='⚠️ Atenção',
            value='Verifique se a saída foi intencional antes de confiscar.',
            inline=False
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text='XnoMercy Guild | Clique para confiscar ou cancelar')

        view = ConfiscarView(departure_id)
        try:
            msg = await ch.send(embed=embed, view=view)
            await database.run_db(database.set_member_departure_message, departure_id, str(ch.id), str(msg.id))
        except Exception as e:
            print(f'[members] erro ao postar aviso de saida de {member.display_name}: {e}', file=sys.stderr)

        await _log(member.guild, f'🚪 **{member.display_name}** saiu do servidor com **{fmt(balance)} prata** de saldo.')


async def setup(bot):
    await bot.add_cog(MembersCog(bot))
