"""
bank.py — Banco da guild: saldos, ranking, ajustes, bônus
"""

import cores
import asyncio
import re
import sys
from datetime import datetime, timedelta, timezone
import discord
from discord import app_commands
from discord.ext import commands

import database
from permissions import is_financial, is_member, SO_LIDERANCA, SO_STAFF
from discord_utils import (log_channel, add_lista, cortar, enviar_embed, sem_derrubar,
                           so_para_quem_pediu, BANCO_FORA, DM_FECHADA, LIM_DESCRICAO)
from view_utils import JA_RESOLVIDO, LoggedView


def fmt(v: float) -> str:
    if v is None:
        return '? prata'
    return f'{v:,.0f} prata'


BRT = timezone(timedelta(hours=-3))


def hora_brt(valor) -> str:
    """'2026-09-27 22:46:19.67+00' (UTC, como o banco grava) -> '27/09/26 19:46'.

    O extrato mostrava o texto cru fatiado — hora UTC, 3h adiantada. Quem
    conferia um deposito das 21h via "00:xx" do dia seguinte."""
    if not valor:
        return ''
    try:
        d = datetime.fromisoformat(str(valor).replace('Z', '+00:00'))
    except ValueError:
        return str(valor)[:16].replace('T', ' ')
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)      # o banco grava em UTC
    return d.astimezone(BRT).strftime('%d/%m/%y %H:%M')


def fmt_saldo(discord_id) -> str:
    """Saldo formatado pra exibicao, ou 'indisponível' se o banco falhar.

    Nunca mostra 0 por causa de erro — isso ja escondeu falha de banco fazendo
    parecer saldo zerado de verdade (ver database.get_player_balance)."""
    ok, valor = database.get_player_balance_display(discord_id)
    return fmt(valor) if ok else 'indisponível'


# Trava de zero digitado a mais, não regra da guild: mudar aqui se um dia precisar.
TETO_PRATA = 1_000_000_000

VALOR_INVALIDO = ('❌ Não entendi esse valor. Escreva o número inteiro: `1.200.000`, `1200000` ou '
                  '`1,200,000`. `10m` e `500k` também valem. O máximo por vez é 1 bilhão.')

_INTEIRO_RE = re.compile(r'\d+|[1-9]\d{0,2}(?:(?:\.\d{3})+|(?:,\d{3})+|(?: \d{3})+)')
_CURTO_RE = re.compile(r'(\d+)(?:[.,](\d{1,2}))? ?([km])')      # 10m, 500k, 1,5m


def parse_prata(texto) -> int | None:
    """Lê um valor de prata escrito como a gente escreve de verdade.

    O campo era `valor: float`, e aí o Discord só aceitava o formato americano:
    digitar **1.200.000** (como se escreve prata em português) era recusado ou lido
    errado. Agora o campo é texto e a interpretação é feita aqui, aceitando:

        1.200.000   1200000   1,200,000   1 200 000   10m   500k   1,5m

    O que dá para ler de dois jeitos é recusado, porque prata mexida por engano não
    volta sozinha (BUG-D7): "12.000.00" virava 1,2 milhão e "1,5" virava 1 prata.
    Por isso separador só com grupos de 3 casas, e decimal só junto de k ou m.

    Devolve prata INTEIRA (centavo não existe no jogo) ou None se não der pra
    entender ou passar do TETO_PRATA — o chamador avisa em vez de gravar valor errado.
    """
    # split() junta também o espaço especial que vem em texto colado (' ').
    s = ' '.join(str(texto or '').lower().split())
    s = re.sub(r' ?(prata|silver)$', '', s)
    negativo = s.startswith('-')
    s = re.sub(r'^[+-] ?', '', s)
    if len(s) > 20:             # nem perto de um valor; int() cai com 4300 dígitos
        return None
    curto = _CURTO_RE.fullmatch(s)
    if curto:
        inteiro, decimal, letra = curto.groups()
        valor = int(inteiro + (decimal or '').ljust(2, '0') + ('0' if letra == 'k' else '0000'))
    elif _INTEIRO_RE.fullmatch(s):
        valor = int(re.sub(r'\D', '', s))
    else:
        return None
    if valor > TETO_PRATA:
        return None
    return -valor if negativo else valor


_ID_RE = re.compile(r'<@!?(\d+)>|(\d{15,20})')

class _Target:
    """Representa um alvo de ação de saldo — ou um discord.Member de verdade (ainda
    no servidor), ou um fallback só com o que temos salvo no banco (saiu da guild,
    mas já teve saldo antes). Deixa adicionar_saldo/pagar_saldo/zerar_saldo tratarem
    os dois casos com o mesmo código, sem precisar de member.send()/display_avatar
    em quem não tem mais Member de verdade."""
    def __init__(self, discord_id, name, member=None):
        self.id = discord_id
        self.display_name = name
        self.member = member  # None = já saiu do servidor

    @property
    def display_avatar(self):
        return self.member.display_avatar if self.member else None

    async def send(self, *a, **kw):
        if self.member:
            await self.member.send(*a, **kw)
        # Sem Member (saiu do servidor), o bot não compartilha mais nenhum
        # servidor com a pessoa — Discord não permite mandar DM nesse caso.


def _resolve_members(guild: discord.Guild, text: str):
    """Extrai menções (@player) e IDs crus separados por espaço/vírgula/quebra de
    linha e resolve pra _Target. Aceita quem já SAIU do servidor, contanto que já
    tenha um registro de saldo no banco (senão qualquer ID errado passaria) —
    necessário pra dar pra confiscar/zerar saldo de quem saiu com saldo positivo.
    Retorna (targets, invalid) — invalid tem os tokens que não bateram com
    ninguém (nem no servidor, nem no banco).

    Consulta o banco (get_player): chamar SEMPRE via database.run_db. Chamada
    direta travava o loop do Discord durante a ida ao banco — e esses comandos
    ainda nem tinham respondido a interação, que expira em 3s."""
    ids, seen = [], set()
    for m1, m2 in _ID_RE.findall(text):
        uid = m1 or m2
        if uid not in seen:
            seen.add(uid)
            ids.append(uid)

    targets, invalid = [], []
    for uid in ids:
        member = guild.get_member(int(uid))
        if member:
            targets.append(_Target(uid, member.display_name, member))
            continue
        player = database.get_player(uid)
        if player:
            targets.append(_Target(uid, player['username'] or uid))
        else:
            invalid.append(uid)
    return targets, invalid


async def _ler_valor(interaction, texto):
    """Lê o valor de prata e avisa a pessoa se não der. Devolve None se não valer.

    Estava copiado em transferir_saldo, adicionar_saldo e pagar_saldo — três
    cópias idênticas, e a mensagem de ajuda tinha que ser mantida igual nas
    três. Num comando que mexe em prata, divergir aqui é como um comando
    aceitar formato que o outro recusa.
    """
    valor = parse_prata(texto)
    if valor is None:
        await interaction.response.send_message(VALOR_INVALIDO, ephemeral=True)
        return None
    if valor <= 0:
        await interaction.response.send_message(
            '❌ O valor precisa ser de pelo menos 1 prata. Confira e tente de novo.', ephemeral=True)
        return None
    return valor


async def _log(guild, message: str):
    # Ver discord_utils.log_channel — texto de log nunca pinga ninguem.
    await log_channel(guild, message)


# ── Lote de prata que falha no meio ────────────────────────────────────────────
# /adicionar_saldo, /pagar_saldo e /zerar_saldo fazem um commit por pessoa.
# Antes uma falha de banco na 3a pessoa subia como exceção: o líder via só
# "Erro inesperado", sem saber que as duas primeiras já tinham recebido, e
# rodava de novo — pagando em dobro (revisão de 29/10, B-03). Agora cada
# pessoa é tratada sozinha e a resposta diz exatamente quem ficou de fora.

NAO_ACHADOS = '⚠️ Não encontrados no servidor — rode de novo SÓ para estes, com a menção ou o ID'


async def _saldo_ou_none(m):
    """Saldo atual pra exibir; None se a leitura falhar (a prata já mudou)."""
    try:
        return (await database.run_db(database.get_player_balance_display, str(m.id)))[1]
    except Exception as e:
        print(f'[bank] saldo de {m.id} pra exibir: {e!r}', file=sys.stderr)
        return None


def _listar_falhas(embed, falharam):
    if falharam:
        add_lista(embed, '🚨 NÃO processados (falha no banco) — rode de novo SÓ para estes',
                  [m.display_name for m in falharam])


async def _avisar_lote_falhou(interaction, falharam, o_que):
    # Só quando ninguém do lote foi processado: nada saiu depois do defer ainda.
    await so_para_quem_pediu(
        interaction,
        f'❌ Falha no banco: {o_que}. Pode rodar o comando de novo para: '
        + ', '.join(m.display_name for m in falharam))


# ── Pergunta do /transferir_saldo ──────────────────────────────────────────────
ERRO_TRANSFERIR = '❌ Erro ao transferir. Nada foi alterado no seu saldo — tente de novo.'
# Depois do clique, a rede pode cair com a gravação já feita: não dá para dizer que nada saiu.
ERRO_NO_CLIQUE = '❌ Não consegui confirmar a transferência. Antes de tentar de novo, veja no `/extrato` se a prata saiu.'


def _sem_saldo(saldo: str, valor: int) -> str:
    return (f'❌ Saldo insuficiente. Você tem **{saldo}** e tentou transferir **{fmt(valor)}**. '
            'Tente um valor menor.')


class ConfirmarTransferencia(LoggedView):
    """A prata só sai no clique (22/12/2026); antes saía no Enter, sem volta.

    A pergunta é privada: só quem usou o comando vê os botões. Quem decide é o
    banco, na hora do clique, porque o saldo pode ter mudado desde a pergunta. Se
    o bot reiniciar antes do clique, os botões não respondem e nada é transferido."""

    def __init__(self, comando: discord.Interaction, usuario: discord.Member, valor: int, motivo: str):
        super().__init__(timeout=120)
        # A interação do COMANDO, e não a do botão: vale 15 minutos, e é por ela que
        # o anúncio público sai desde 24/11.
        self.comando = comando
        self.usuario, self.valor, self.motivo = usuario, valor, motivo
        self.resolvido = False

    async def _mostrar(self, texto: str):
        """Troca a pergunta por este texto, sem botões. Falhar aqui não pode parar o
        resto: a prata pode já ter saído."""
        try:
            await self.comando.edit_original_response(content=texto, view=None)
        except Exception as e:
            print(f'[bank] mensagem da transferencia de {self.comando.user.id}: {e!r}', file=sys.stderr)

    async def _primeiro_clique(self, interaction: discord.Interaction, texto: str) -> bool:
        if self.resolvido:
            await interaction.response.send_message(JA_RESOLVIDO, ephemeral=True)
            return False
        # ANTES de qualquer await: é isto que impede dois cliques juntos de
        # transferirem duas vezes. Sem stop(): com a view parada, o segundo clique
        # ficaria sem resposta.
        self.resolvido = True
        try:
            await interaction.response.edit_message(content=texto, view=None)
        except Exception as e:
            print(f'[bank] clique da transferencia de {self.comando.user.id}: {e!r}', file=sys.stderr)
            await self._mostrar(texto)
        return True

    @discord.ui.button(label='✅ Transferir', style=discord.ButtonStyle.success)
    async def transferir(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await self._primeiro_clique(interaction, '⏳ Transferindo…'):
            await self._transferir()

    @discord.ui.button(label='❌ Cancelar', style=discord.ButtonStyle.secondary)
    async def cancelar(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._primeiro_clique(interaction, 'Transferência cancelada: nada foi transferido.')

    async def on_timeout(self):
        if not self.resolvido:
            self.resolvido = True
            await self._mostrar('⌛ Passaram 2 minutos sem confirmação: nada foi transferido. '
                                'Se ainda quiser transferir, use o comando de novo.')

    async def _transferir(self):
        remetente, usuario = self.comando.user, self.usuario
        valor, motivo = self.valor, self.motivo
        try:
            ok, novo = await database.run_db(
                database.transfer_balance,
                str(remetente.id), remetente.display_name,
                str(usuario.id), usuario.display_name,
                valor, motivo
            )
        except Exception as e:
            print(f'[bank] erro na transferencia {remetente.id} -> {usuario.id}: {e}', file=sys.stderr)
            await self._mostrar(ERRO_NO_CLIQUE)
            return

        if not ok:
            saldo = await database.run_db(fmt_saldo, str(remetente.id))
            await self._mostrar(_sem_saldo(saldo, valor))
            return

        # O saldo de quem transferiu fica só pra ele; o canal vê a transferência.
        await self._mostrar(f'✅ Transferiu **{fmt(valor)}** para {usuario.mention}. '
                            f'Seu saldo agora: **{fmt(novo)}**.')
        embed = discord.Embed(title='🔄 Transferência Realizada!', color=cores.OURO)
        embed.set_author(name=remetente.display_name, icon_url=remetente.display_avatar.url)
        embed.add_field(name='➡️ Para',          value=usuario.mention, inline=True)
        embed.add_field(name='💸 Valor',          value=fmt(valor),      inline=True)
        if motivo:
            embed.add_field(name='📝 Motivo', value=motivo, inline=False)
        embed.set_footer(text='XnoMercy Guild')
        try:
            await self.comando.followup.send(content=usuario.mention, embed=embed, ephemeral=False)
        except Exception as e:
            print(f'[bank] anuncio da transferencia {remetente.id} -> {usuario.id}: {e!r}', file=sys.stderr)

        await _log(self.comando.guild,
            f'🔄 **{remetente.display_name}** transferiu **{fmt(valor)}** para **{usuario.display_name}**.'
            + (f' Motivo: {motivo}' if motivo else ''))

        with sem_derrubar('transferir_saldo: DM', *DM_FECHADA):
            saldo_dest = await database.run_db(fmt_saldo, str(usuario.id))
            dm = discord.Embed(
                title='🔄 Você recebeu uma transferência!',
                description=(f'**{remetente.display_name}** te transferiu **{fmt(valor)}**.\n'
                             + (f'Motivo: {motivo}\n' if motivo else '')
                             + f'Seu saldo atual: **{saldo_dest}**'),
                color=cores.OURO
            )
            await usuario.send(embed=dm)


class BankCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    # ── /meu-saldo ─────────────────────────────────────────────────────────────
    @app_commands.command(name='meu-saldo', description='Veja seu saldo e ranking na guild.')
    async def meu_saldo(self, interaction: discord.Interaction):
        user = interaction.user
        # defer + run_db: as tres consultas abaixo rodavam DIRETO no laço de
        # eventos. Enquanto duravam, o bot inteiro ficava parado — inclusive
        # botões de outras pessoas — e passando de 3s o Discord já tinha
        # desistido da interação.
        await interaction.response.defer()
        # ensure_player NAO entra aqui: ele faz ON CONFLICT DO UPDATE SET
        # username=..., entao um comando de LEITURA sobrescrevia o nome no
        # banco com o display_name do Discord, prefixo de cargo incluso.
        # Dai vieram os "[NM] Fulano" e "AMG Beltrano" da auditoria.
        try:
            balance = await database.run_db(database.get_player_balance, str(user.id))
        except Exception as e:
            print(f'[bank] erro ao ler saldo de {user.id}: {e!r}', file=sys.stderr)
            # O saldo é público (decisão de 20/12); o erro, só para quem pediu (UX-1).
            await so_para_quem_pediu(
                interaction, '⚠️ Não consegui consultar o saldo agora. Tente de novo em instantes.')
            return
        rank    = await database.run_db(database.get_player_rank, str(user.id))

        embed = discord.Embed(title='💰 Saldo do Player', color=cores.OURO)
        embed.set_author(name=user.display_name, icon_url=user.display_avatar.url)
        embed.add_field(name='Player',      value=user.mention,                  inline=True)
        embed.add_field(name='Saldo Atual', value=fmt(balance),                  inline=True)
        embed.add_field(name='Ranking',     value=f'#{rank}' if rank else 'N/A', inline=True)
        embed.set_thumbnail(url=user.display_avatar.url)
        embed.set_footer(text='XnoMercy Guild')
        await interaction.followup.send(embed=embed)

    # ── /extrato ───────────────────────────────────────────────────────────────
    @app_commands.command(name='extrato', description='Veja seu histórico de créditos e débitos na guild.')
    async def extrato(self, interaction: discord.Interaction):
        user = interaction.user
        await interaction.response.defer(ephemeral=True)
        # ensure_player NAO entra aqui: ele faz ON CONFLICT DO UPDATE SET
        # username=..., entao um comando de LEITURA sobrescrevia o nome no
        # banco com o display_name do Discord, prefixo de cargo incluso.
        # Dai vieram os "[NM] Fulano" e "AMG Beltrano" da auditoria.
        txs = await database.run_db(database.get_player_transactions, str(user.id), 15)

        embed = discord.Embed(title='📜 Extrato de Saldo', color=cores.OURO)
        embed.set_author(name=user.display_name, icon_url=user.display_avatar.url)
        if not txs:
            embed.description = 'Nenhuma movimentação registrada ainda.'
        else:
            lines = []
            for t in txs:
                sign = '+' if t['amount'] >= 0 else ''
                data = hora_brt(t['created_at'])
                desc = t['description'] or t['type']
                lines.append(f"`{data}` **{sign}{fmt(t['amount'])}** — {desc}")
            embed.description = '\n'.join(lines)
            saldo = await database.run_db(fmt_saldo, str(user.id))
            embed.set_footer(text=f'Últimas {len(txs)} movimentações · saldo atual: {saldo}')
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── /transferir_saldo ──────────────────────────────────────────────────────
    @app_commands.command(name='transferir_saldo', description='Transfere prata do SEU saldo para outro player.')
    @app_commands.describe(
        usuario='Quem vai receber a prata',
        valor  ='Quanto transferir — ex: 1.200.000 ou 1200000',
        motivo ='Motivo (opcional — aparece no extrato dos dois)'
    )
    async def transferir_saldo(self, interaction: discord.Interaction,
                               usuario: discord.Member, valor: str, motivo: str = ''):
        remetente = interaction.user

        # Qualquer membro pode transferir o PRÓPRIO saldo — não é ação de gestão.
        if not is_member(remetente):
            await interaction.response.send_message(
                '❌ Só membros da guild podem transferir prata. Se você é membro, peça para a staff '
                'conferir seu cargo.', ephemeral=True)
            return
        if usuario.id == remetente.id:
            await interaction.response.send_message(
                '❌ Você não pode transferir para si mesmo. Escolha outra pessoa.', ephemeral=True)
            return
        if usuario.bot:
            await interaction.response.send_message(
                '❌ Não dá pra transferir para um bot. Escolha um player.', ephemeral=True)
            return
        valor = await _ler_valor(interaction, valor)
        if valor is None:
            return

        motivo = (motivo or '').strip()[:150]

        # Daqui pra baixo tudo toca o banco: defer antes, followup depois.
        # Defer PRIVADO (24/11/2026): com o defer público, o 1º followup herda o
        # público e o ephemeral=True é ignorado — "❌ Saldo insuficiente. Você
        # tem X" aparecia pro canal inteiro. Agora a 1ª resposta é só de quem
        # usou o comando; o anúncio da transferência vai num followup público.
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            saldo = await database.run_db(database.get_player_balance, str(remetente.id))
        except Exception as e:
            print(f'[bank] saldo de {remetente.id} antes da transferencia: {e!r}', file=sys.stderr)
            await interaction.followup.send(ERRO_TRANSFERIR, ephemeral=True)
            return
        if saldo < valor:
            await interaction.followup.send(_sem_saldo(fmt(saldo), valor), ephemeral=True)
            return

        # A prata só sai no clique: ver ConfirmarTransferencia.
        await interaction.followup.send(
            f'🔄 Transferir **{fmt(valor)}** para {usuario.mention} (**{usuario.display_name}**)?\n'
            f'Você fica com **{fmt(saldo - valor)}**. A prata sai na hora e não volta sozinha: '
            'confira o nome e o valor.',
            view=ConfirmarTransferencia(interaction, usuario, valor, motivo), ephemeral=True)

    # ── /extrato_membro ────────────────────────────────────────────────────────
    @app_commands.command(name='extrato_membro', description='[LÍDER] Ver o extrato de um player (funciona pra quem já saiu).')
    @app_commands.describe(usuario='Menção, ID, ou o NOME (pra quem já saiu do servidor)')
    async def extrato_membro(self, interaction: discord.Interaction, usuario: str):
        # `str` em vez de `discord.Member`: o seletor do Discord só lista quem está
        # no servidor AGORA, e é justamente de quem SAIU que a auditoria precisa —
        # quanto recebeu antes de sair, conferir print de pagamento, fechar conta.
        # O Oseias travou nisso procurando alguém que já tinha saído, em 06/09.
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        # 1. Menção ou ID cru resolve direto (inclusive de quem saiu, via banco).
        alvos, _ = await database.run_db(_resolve_members, interaction.guild, usuario)
        if alvos:
            # display_name: _Target nao tem .name — era AttributeError em toda
            # consulta por mencao ou ID (24/09, 2x no log). So o caminho por NOME
            # funcionava, porque nao passa por aqui.
            did, nome = alvos[0].id, alvos[0].display_name
        else:
            # 2. Senão é nome. Busca no banco, que guarda quem já saiu.
            achados = await database.run_db(database.buscar_jogador_por_nome, usuario)
            if achados is None:
                await interaction.followup.send(BANCO_FORA, ephemeral=True)
                return
            if not achados:
                await interaction.followup.send(
                    f'❌ Ninguém com `{usuario}` no nome tem registro no banco. Confira o nome ou cole o ID '
                    f'do Discord.\nSe a pessoa nunca movimentou prata, não há extrato pra mostrar.',
                    ephemeral=True)
                return
            if len(achados) > 1:
                # Escolher sozinho seria chutar em cima de dinheiro. Lista e deixa
                # a pessoa apontar pelo ID.
                lista = '\n'.join(f'• `{a["discord_id"]}` — **{a["username"]}** '
                                  f'({fmt(a["balance"])})' for a in achados[:10])
                await interaction.followup.send(
                    f'Achei **{len(achados)}** com `{usuario}` no nome. '
                    f'Rode de novo com o ID:\n{lista}', ephemeral=True)
                return
            did, nome = achados[0]['discord_id'], achados[0]['username']

        # ensure_player SAIU daqui de propósito. Ele faz
        # `ON CONFLICT DO UPDATE SET username=...`, então auditar alguém
        # SOBRESCREVIA o nome no banco com o display_name do Discord — prefixo de
        # cargo e tudo. É de onde vieram os "[NM] Fulano", "AMG Beltrano" e
        # "[Officer] Ciclano" que apareceram na auditoria de 08/08. Comando de
        # leitura não escreve.
        txs = await database.run_db(database.get_player_transactions, did, 25)

        membro = interaction.guild.get_member(int(did)) if did.isdigit() else None
        embed = discord.Embed(title='📜 Extrato (Auditoria)', color=cores.OURO)
        if membro:
            embed.set_author(name=membro.display_name, icon_url=membro.display_avatar.url)
        else:
            embed.set_author(name=f'{nome} (não está mais no servidor)')
        if not txs:
            embed.description = 'Nenhuma movimentação registrada ainda.'
        else:
            lines = []
            for t in txs:
                sign = '+' if t['amount'] >= 0 else ''
                data = hora_brt(t['created_at'])
                desc = t['description'] or t['type']
                by = f" (por {t['created_by']})" if t['created_by'] else ''
                lines.append(f"`{data}` **{sign}{fmt(t['amount'])}** — {desc}{by}")
            embed.description = cortar('\n'.join(lines), LIM_DESCRICAO)
            saldo = await database.run_db(fmt_saldo, did)
            embed.set_footer(text=f'Últimas {len(txs)} movimentações · saldo atual: {saldo}')
        await enviar_embed(interaction.followup, embed, rotulo='extrato_membro',
                           ephemeral=True)

    # ── /saldo_membro ──────────────────────────────────────────────────────────
    @app_commands.command(name='saldo_membro', description='[LÍDER] Ver o saldo de um player específico.')
    @app_commands.describe(usuario='Player que deseja consultar')
    async def saldo_membro(self, interaction: discord.Interaction, usuario: discord.Member):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        # ensure_player NAO entra aqui: ele faz ON CONFLICT DO UPDATE SET
        # username=..., entao um comando de LEITURA sobrescrevia o nome no
        # banco com o display_name do Discord, prefixo de cargo incluso.
        # Dai vieram os "[NM] Fulano" e "AMG Beltrano" da auditoria.
        try:
            balance = await database.run_db(database.get_player_balance, str(usuario.id))
        except Exception as e:
            print(f'[bank] erro ao ler saldo de {usuario.id}: {e!r}', file=sys.stderr)
            await interaction.followup.send(
                '⚠️ Não consegui consultar o saldo agora. Tente de novo em instantes.',
                ephemeral=True)
            return
        rank    = await database.run_db(database.get_player_rank, str(usuario.id))

        embed = discord.Embed(title='💰 Saldo do Player', color=cores.OURO)
        embed.set_author(name=usuario.display_name, icon_url=usuario.display_avatar.url)
        embed.add_field(name='Player',      value=usuario.mention,               inline=True)
        embed.add_field(name='Saldo Atual', value=fmt(balance),                  inline=True)
        embed.add_field(name='Ranking',     value=f'#{rank}' if rank else 'N/A', inline=True)
        embed.set_thumbnail(url=usuario.display_avatar.url)
        embed.set_footer(text=f'Consultado por {interaction.user.display_name}')
        await interaction.followup.send(embed=embed, ephemeral=True)

    # ── /saldos ────────────────────────────────────────────────────────────────
    @app_commands.command(name='saldos', description='Ver todos os saldos da guild. (Staff e acima)')
    async def saldos(self, interaction: discord.Interaction):
        from permissions import has_permission
        # Apenas cargo Staff (e acima: Officer, Sub Officer, Vice Líder, Líder)
        if not has_permission(interaction.user, 'support_tickets'):
            await interaction.response.send_message(SO_STAFF, ephemeral=True)
            return

        # get_all_balances varre a tabela inteira de players. Rodando direto no
        # laço de eventos, o bot inteiro parava enquanto a consulta durava — e
        # foi assim que um /saldos travou o botão de aprovar split de outra
        # pessoa, que nem chegou a ser respondido dentro dos 3s do Discord.
        await interaction.response.defer()
        balances = await database.run_db(database.get_all_balances)
        if not balances:
            await so_para_quem_pediu(interaction, BANCO_FORA if balances is None else '📭 Nenhum saldo registrado.')
            return

        medals = ['🥇', '🥈', '🥉']
        lines  = []
        total  = 0.0
        for i, row in enumerate(balances):
            prefix = medals[i] if i < 3 else f'`{i+1}.`'
            # A menção <@id> só vira nome se a pessoa ainda estiver no servidor.
            # Pra quem saiu ela fica "<@900000000000000001>" cru — foi o que o
            # Oseias viu em 06/09 e leu como "nome com número".
            #
            # Já havia um fallback aqui, e ele NÃO bastava, por dois motivos que
            # aparecem juntos na mesma tela:
            #
            #   1. `guild.get_member()` lê o cache local do bot. Se o bot perdeu o
            #      evento de saída (reconexão, por exemplo), a pessoa continua no
            #      cache: o código acha que está no servidor, não põe o nome, e o
            #      Discord do outro lado não consegue renderizar. Linha ilegível.
            #   2. quando o `username` no banco está vazio, o fallback rendia " ()".
            #
            # Agora o nome entra sempre que EXISTE e a menção pode falhar, e a
            # ausência dele é DITA em vez de virar parêntese vazio. Duplicar
            # "@Fulano (Fulano)" numa linha ou outra é preço barato perto de uma
            # linha em que não dá pra saber de quem é a prata.
            membro = interaction.guild.get_member(int(row['discord_id']))
            bruto = (row['username'] or '').strip()
            # Tira o prefixo de cargo do apelido do Discord ("[NM] ", "[AMG] ").
            # Ele vazou pro banco por meses (ver o comentário sobre ensure_player
            # no extrato_membro) e não é o nome da pessoa no jogo.
            limpo = re.sub(r'^\[[^\]]{1,10}\]\s*', '', bruto)
            if membro:
                nome = ''
            elif limpo:
                nome = f' ({limpo})'
            else:
                # Sem nome no banco E fora do servidor: a linha viraria só o ID.
                # Dizer isso é melhor que deixar parecer defeito de renderização,
                # e aponta pro comando que resolve.
                nome = ' (_sem nome salvo — use `/quem_e` com esse ID_)'
            lines.append(f'{prefix} <@{row["discord_id"]}>{nome} — {fmt(row["balance"])}')
            total += row['balance']

        # A description de um embed só aguenta 4096 caracteres — mostrando TODO
        # mundo (não só um top N) uma guild grande passa disso fácil. Quebra em
        # várias mensagens em vez de cortar a lista ou estourar erro do Discord.
        CHUNK = 40
        pages = ['\n'.join(lines[i:i + CHUNK]) for i in range(0, len(lines), CHUNK)]

        for i, page in enumerate(pages):
            title = '💰 Saldos da Guild XnoMercy'
            if len(pages) > 1:
                title += f' ({i+1}/{len(pages)})'
            embed = discord.Embed(title=title, description=page, color=cores.OURO)
            if i == len(pages) - 1:
                embed.add_field(name='📊 Total em circulação', value=fmt(total), inline=False)
            embed.set_footer(text=f'XnoMercy Guild | {len(balances)} players com saldo')
            await interaction.followup.send(embed=embed)

    # ── /adicionar_saldo ───────────────────────────────────────────────────────
    @app_commands.command(name='adicionar_saldo', description='[LÍDER] Adiciona prata ao saldo de um ou mais players.')
    @app_commands.describe(
        usuarios='Um ou mais players — @mencione todos ou cole os IDs separados por espaço/vírgula',
        valor   ='Valor por pessoa — ex: 1.200.000 ou 1200000',
        motivo  ='Motivo do bônus'
    )
    async def adicionar_saldo(self, interaction: discord.Interaction, usuarios: str, valor: str, motivo: str = 'Bônus da liderança'):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return
        # Corta ANTES de mexer em prata. O motivo vai pra um campo de embed, e
        # campo de embed estoura em 1024 — a API recusa a mensagem INTEIRA com
        # 400. Como o crédito acontece antes do envio, um motivo longo creditava
        # a prata e devolvia erro pra quem executou, que naturalmente rodaria de
        # novo: pagamento em dobro. É o mesmo desfecho que motivou o defer logo
        # abaixo, por outra porta. Também limita o que entra na descrição da
        # transação, que é o que a pessoa lê no /extrato.
        motivo = (motivo or '').strip()[:150] or 'Bônus da liderança'
        valor = await _ler_valor(interaction, valor)
        if valor is None:
            return

        members, invalid = await database.run_db(_resolve_members, interaction.guild, usuarios)
        if not members:
            await interaction.response.send_message(
                '❌ Nenhum player válido encontrado. Mencione (@player) ou cole o ID de quem vai receber.',
                ephemeral=True)
            return

        results = []
        # Defer ANTES do loop que mexe em prata. O Discord exige a 1a resposta em
        # 3s e estes comandos so respondiam depois de percorrer todos os membros:
        # com o Postgres um pouco lento, o token expirava COM A PRATA JA MOVIMENTADA,
        # o lider via 'a aplicacao nao respondeu' e rodava de novo — pagando 2x.
        # Deferir da 15 minutos no lugar de 3 segundos. As validacoes acima ficam
        # antes de proposito: continuam usando response.send_message efemero.
        await interaction.response.defer()

        # run_db em cada uma: sao 3 consultas POR PESSOA, e o comando aceita
        # varios de uma vez. Rodando no laço de eventos, uma chamada com 20
        # jogadores travava o bot inteiro por segundos.
        falharam = []
        for m in members:
            # extrato= grava a linha do /extrato na MESMA transacao do saldo. Eram
            # duas chamadas separadas, cada uma com seu commit: se a segunda
            # falhasse, a prata mudava e o extrato nao registrava nada.
            try:
                await database.run_db(database.update_player_balance, str(m.id), m.display_name, valor,
                                      ('bonus', motivo, interaction.user.display_name))
            except Exception as e:
                print(f'[adicionar_saldo] {m.id}: {e!r}', file=sys.stderr)
                falharam.append(m)
                continue
            results.append((m, await _saldo_ou_none(m)))
        if not results:
            await _avisar_lote_falhou(interaction, falharam, 'Nenhum saldo foi alterado')
            return

        if len(results) == 1:
            m, novo = results[0]
            embed = discord.Embed(title='➕ Saldo Adicionado!', color=cores.VERDE)
            embed.set_author(name=m.display_name, icon_url=m.display_avatar.url if m.display_avatar else None)
            embed.add_field(name='➕ Adicionado',  value=fmt(valor), inline=True)
            embed.add_field(name='💎 Saldo Atual', value=fmt(novo),  inline=True)
        else:
            embed = discord.Embed(title=f'➕ Saldo Adicionado ({len(results)} players)!', color=cores.VERDE)
            # cortar(): a descricao tambem cresce com o numero de jogadores e
            # estoura em 4096 pelo mesmo caminho dos campos acima.
            embed.description = cortar('\n'.join(
                f'**{m.display_name}** — {fmt(valor)} (saldo atual: {fmt(novo)})'
                for m, novo in results), LIM_DESCRICAO)
        # Lista de tamanho variavel num campo so estoura os 1024 do Discord, que
        # recusa a mensagem INTEIRA com 400. E aqui a prata JA foi movimentada no
        # laco acima — o lider veria erro, rodaria de novo, e pagaria duas vezes.
        # E' o mesmo defeito do `motivo` longo, ja corrigido cortando na entrada;
        # estes campos ficaram de fora daquela passada.
        embed.add_field(name='📝 Motivo', value=motivo, inline=False)
        if invalid:
            add_lista(embed, NAO_ACHADOS, invalid)
        _listar_falhas(embed, falharam)
        embed.set_footer(text=f'Por {interaction.user.display_name}')
        await enviar_embed(interaction.followup, embed, rotulo='adicionar_saldo')

        nomes = ', '.join(m.display_name for m, _ in results)
        await _log(interaction.guild,
            f'➕ **{interaction.user.display_name}** adicionou **{fmt(valor)}** para **{nomes}**. Motivo: {motivo}')
        for m, novo in results:
            with sem_derrubar('adicionar_saldo: DM', *DM_FECHADA):
                dm = discord.Embed(
                    title='💰 Você recebeu prata!',
                    description=f'**{fmt(valor)}** adicionados ao seu saldo!\nMotivo: {motivo}\nSaldo atual: **{fmt(novo)}**',
                    color=cores.OURO
                )
                await m.send(embed=dm)

    # ── /pagar_saldo ────────────────────────────────────────────────────────────
    @app_commands.command(name='pagar_saldo', description='[LÍDER] Paga (remove do saldo) a prata devida a um ou mais players.')
    @app_commands.describe(
        usuarios='Um ou mais players — @mencione todos ou cole os IDs separados por espaço/vírgula',
        valor    ='Valor por pessoa — ex: 1.200.000 ou 1200000',
        motivo   ='Motivo do pagamento'
    )
    async def pagar_saldo(self, interaction: discord.Interaction, usuarios: str, valor: str, motivo: str = 'Pagamento manual'):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return
        # Mesmo motivo do /adicionar_saldo: corta antes de mexer em prata, senão
        # um motivo longo faz o embed ser recusado DEPOIS do débito.
        motivo = (motivo or '').strip()[:150] or 'Pagamento manual'
        valor = await _ler_valor(interaction, valor)
        if valor is None:
            return

        members, invalid = await database.run_db(_resolve_members, interaction.guild, usuarios)
        if not members:
            await interaction.response.send_message(
                '❌ Nenhum player válido encontrado. Mencione (@player) ou cole o ID de quem está sendo pago.',
                ephemeral=True)
            return

        results, insufficient = [], []
        # Defer ANTES do loop que mexe em prata. O Discord exige a 1a resposta em
        # 3s e estes comandos so respondiam depois de percorrer todos os membros:
        # com o Postgres um pouco lento, o token expirava COM A PRATA JA MOVIMENTADA,
        # o lider via 'a aplicacao nao respondeu' e rodava de novo — pagando 2x.
        # Deferir da 15 minutos no lugar de 3 segundos. As validacoes acima ficam
        # antes de proposito: continuam usando response.send_message efemero.
        await interaction.response.defer()

        falharam = []
        for m in members:
            # Débito atômico (checa saldo e debita na mesma query) — ler o saldo e
            # só depois debitar deixava dois Líderes pagarem a mesma pessoa ao
            # mesmo tempo e o saldo ficar NEGATIVO.
            try:
                novo = await database.run_db(database.debit_player_balance, str(m.id), m.display_name, valor,
                                             ('payment', motivo, interaction.user.display_name))
            except Exception as e:
                print(f'[pagar_saldo] {m.id}: {e!r}', file=sys.stderr)
                falharam.append(m)
                continue
            if novo is None:
                try:
                    saldo = await database.run_db(fmt_saldo, str(m.id))
                except Exception as e:
                    print(f'[pagar_saldo] saldo de {m.id}: {e!r}', file=sys.stderr)
                    saldo = '?'
                insufficient.append(f'{m.display_name} (tem só {saldo})')
                continue
            results.append((m, novo))

        if not results and falharam:
            await _avisar_lote_falhou(interaction, falharam, 'Ninguém foi pago')
            return
        if not results:
            await so_para_quem_pediu(
                interaction, '❌ Saldo insuficiente pra todo mundo listado. Ninguém foi pago; confira o '
                             'valor e tente de novo:\n' + '\n'.join(insufficient))
            return

        if len(results) == 1:
            m, novo = results[0]
            embed = discord.Embed(title='✅ Pagamento Realizado!', color=cores.VERDE)
            embed.set_author(name=m.display_name, icon_url=m.display_avatar.url if m.display_avatar else None)
            embed.add_field(name='💸 Pago',        value=fmt(valor), inline=True)
            embed.add_field(name='💎 Saldo Atual', value=fmt(novo),  inline=True)
        else:
            embed = discord.Embed(title=f'✅ Pagamento Realizado ({len(results)} players)!', color=cores.VERDE)
            # cortar(): a descricao tambem cresce com o numero de jogadores e
            # estoura em 4096 pelo mesmo caminho dos campos acima.
            embed.description = cortar('\n'.join(
                f'**{m.display_name}** — {fmt(valor)} (saldo atual: {fmt(novo)})'
                for m, novo in results), LIM_DESCRICAO)
        # Lista de tamanho variavel num campo so estoura os 1024 do Discord, que
        # recusa a mensagem INTEIRA com 400. E aqui a prata JA foi movimentada no
        # laco acima — o lider veria erro, rodaria de novo, e pagaria duas vezes.
        # E' o mesmo defeito do `motivo` longo, ja corrigido cortando na entrada;
        # estes campos ficaram de fora daquela passada.
        embed.add_field(name='📝 Motivo', value=motivo, inline=False)
        if invalid:
            add_lista(embed, NAO_ACHADOS, invalid)
        if insufficient:
            # O mais provavel dos tres: numa CTA de 30 pessoas cada linha e'
            # "Fulano (tem so 12.500)" — uns 25 nomes ja estouram o campo.
            add_lista(embed, '⚠️ Saldo insuficiente (pulado)', insufficient)
        _listar_falhas(embed, falharam)
        embed.set_footer(text=f'Por {interaction.user.display_name}')
        await enviar_embed(interaction.followup, embed, rotulo='pagar_saldo')

        nomes = ', '.join(m.display_name for m, _ in results)
        await _log(interaction.guild,
            f'✅ **{interaction.user.display_name}** pagou **{fmt(valor)}** para **{nomes}**. Motivo: {motivo}')
        for m, novo in results:
            with sem_derrubar('pagar_saldo: DM', *DM_FECHADA):
                dm = discord.Embed(
                    title='✅ Você foi pago!',
                    description=f'**{fmt(valor)}** pagos e removidos do seu saldo.\nMotivo: {motivo}\nSaldo atual: **{fmt(novo)}**',
                    color=cores.VERDE
                )
                await m.send(embed=dm)

    # ── /zerar_saldo ───────────────────────────────────────────────────────────
    @app_commands.command(name='zerar_saldo', description='[LÍDER] Zera o saldo de um ou mais players após pagamento.')
    @app_commands.describe(usuarios='Um ou mais players — @mencione todos ou cole os IDs separados por espaço/vírgula')
    async def zerar_saldo(self, interaction: discord.Interaction, usuarios: str):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return

        members, invalid = await database.run_db(_resolve_members, interaction.guild, usuarios)
        if not members:
            await interaction.response.send_message(
                '❌ Nenhum player válido encontrado. Mencione (@player) ou cole o ID de quem vai ter o saldo zerado.',
                ephemeral=True)
            return

        results = []
        # Defer ANTES do loop que mexe em prata. O Discord exige a 1a resposta em
        # 3s e estes comandos so respondiam depois de percorrer todos os membros:
        # com o Postgres um pouco lento, o token expirava COM A PRATA JA MOVIMENTADA,
        # o lider via 'a aplicacao nao respondeu' e rodava de novo — pagando 2x.
        # Deferir da 15 minutos no lugar de 3 segundos. As validacoes acima ficam
        # antes de proposito: continuam usando response.send_message efemero.
        await interaction.response.defer()

        falharam = []
        for m in members:
            # Zera e devolve o saldo antigo na mesma query — ler e só depois zerar
            # deixava dois admins zerando junto registrarem DUAS transações do
            # mesmo valor, inflando o débito no extrato de auditoria.
            try:
                old = await database.run_db(database.zero_player_balance, str(m.id), m.display_name,
                                            ('withdrawal', 'Saldo zerado — pagamento efetuado',
                                             interaction.user.display_name))
            except Exception as e:
                print(f'[zerar_saldo] {m.id}: {e!r}', file=sys.stderr)
                falharam.append(m)
                continue
            results.append((m, old))
        if not results:
            await _avisar_lote_falhou(interaction, falharam, 'Nenhum saldo foi zerado')
            return

        if len(results) == 1:
            m, old = results[0]
            embed = discord.Embed(
                title='✅ Saldo Zerado',
                description=f'Saldo de **{m.display_name}** zerado.\nValor pago: **{fmt(old)}**',
                color=cores.VERDE
            )
        else:
            embed = discord.Embed(title=f'✅ Saldo Zerado ({len(results)} players)', color=cores.VERDE)
            embed.description = cortar(
                '\n'.join(f'**{m.display_name}** — {fmt(old)}' for m, old in results),
                LIM_DESCRICAO)
        # Lista de tamanho variavel num campo so estoura os 1024 do Discord, que
        # recusa a mensagem INTEIRA com 400. E aqui a prata JA foi movimentada no
        # laco acima — o lider veria erro, rodaria de novo, e pagaria duas vezes.
        # E' o mesmo defeito do `motivo` longo, ja corrigido cortando na entrada;
        # estes campos ficaram de fora daquela passada.
        if invalid:
            add_lista(embed, NAO_ACHADOS, invalid)
        _listar_falhas(embed, falharam)
        embed.set_footer(text=f'Por {interaction.user.display_name}')
        await enviar_embed(interaction.followup, embed, rotulo='zerar_saldo')

        nomes = ', '.join(f'{m.display_name} ({fmt(old)})' for m, old in results)
        await _log(interaction.guild,
            f'💸 **{interaction.user.display_name}** zerou o saldo de **{nomes}**')
        for m, old in results:
            with sem_derrubar('zerar_saldo: DM', *DM_FECHADA):
                dm = discord.Embed(
                    title='💰 Seu saldo foi zerado!',
                    description=f'**{fmt(old)}** registrados como pagos.\nSaldo atual: **0 prata**.',
                    color=cores.OURO
                )
                await m.send(embed=dm)

    # ── /configurar_taxa ───────────────────────────────────────────────────────
    @app_commands.command(name='configurar_taxa', description='[LÍDER] Configura as taxas de loot.')
    @app_commands.describe(guild_tax='Taxa da guild %', vendor_tax='Taxa do vendedor %')
    async def configurar_taxa(self, interaction: discord.Interaction, guild_tax: float = None, vendor_tax: float = None):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return

        # Esta checagem vem ANTES do defer: não depende do banco, e assim o aviso
        # continua privado enquanto o defer abaixo precisa ser público.
        if guild_tax is None and vendor_tax is None:
            await interaction.response.send_message('⚠️ Informe ao menos uma taxa.', ephemeral=True)
            return

        # Mesmo limite da tela /gestao/taxas: a taxa é uma só, gravada no mesmo lugar.
        if any(t is not None and not 0 <= t <= 100 for t in (guild_tax, vendor_tax)):
            await interaction.response.send_message(
                '❌ A taxa precisa estar entre 0 e 100. Confira o número e tente de novo.', ephemeral=True)
            return

        # defer PÚBLICO de propósito — a confirmação lá embaixo é pública, e o
        # defer tem que combinar com ela. Com defer(ephemeral=True) a resposta
        # sairia privada e a guild deixaria de ver a mudança de taxa.
        await interaction.response.defer()
        changed = []
        if guild_tax is not None:
            await database.run_db(database.set_config, 'guild_tax', str(guild_tax))
            changed.append(f'🏛️ Guild: **{guild_tax}%**')
        if vendor_tax is not None:
            await database.run_db(database.set_config, 'vendor_tax', str(vendor_tax))
            changed.append(f'🛒 Vendedor: **{vendor_tax}%**')

        # Público (não ephemeral): muda o payout de TODO evento/split futuro, então a
        # guild toda tem interesse em ver — mesmo critério dos outros comandos
        # financeiros (/adicionar_saldo, /pagar_saldo, /zerar_saldo).
        embed = discord.Embed(title='✅ Taxas Atualizadas', description='\n'.join(changed), color=cores.VERDE)
        await interaction.followup.send(embed=embed)

        # Afeta o payout de TODO evento/split futuro — sem log aqui, uma mudança de
        # taxa não deixava rastro nenhum no canal de auditoria (diferente de
        # adicionar/remover/zerar saldo, que sempre logam).
        await _log(interaction.guild,
            f'⚙️ **{interaction.user.display_name}** alterou as taxas: {", ".join(changed)}')

    # ── /ver_taxas ─────────────────────────────────────────────────────────────
    @app_commands.command(name='ver_taxas', description='[LÍDER] Ver as taxas configuradas.')
    async def ver_taxas(self, interaction: discord.Interaction):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        guild_tax  = await database.run_db(database.get_config, 'guild_tax')
        vendor_tax = await database.run_db(database.get_config, 'vendor_tax')

        embed = discord.Embed(title='⚙️ Taxas Configuradas', color=cores.OURO)
        embed.add_field(name='🏛️ Taxa da Guild',    value=f'{guild_tax}%',  inline=True)
        embed.add_field(name='🛒 Taxa do Vendedor', value=f'{vendor_tax}%', inline=True)
        embed.add_field(name='🔧 Reparo',           value='Informado pelo Puxador por evento',      inline=True)
        await interaction.followup.send(embed=embed, ephemeral=True)


    # ── /extrato_dia ───────────────────────────────────────────────────────────
    @app_commands.command(
        name='extrato_dia',
        description='Extrato dos eventos depositados no dia. (Staff e acima)')
    @app_commands.describe(
        dias_atras='0 = hoje, 1 = ontem, e assim por diante (padrão: hoje)',
        publico='Posta no canal pra todos verem (padrão: só você vê)')
    async def extrato_dia(self, interaction: discord.Interaction,
                          dias_atras: int = 0, publico: bool = False):
        """Extrato do dia sem precisar consultar o banco na mão.

        Nasceu de um pedido que até então exigia alguém abrir o Postgres. O
        fechamento (o que ficou pra guild) entra de propósito: sem ele o
        relatório mostra o que saiu e esconde o que entrou pro caixa.
        """
        from permissions import has_permission
        if not has_permission(interaction.user, 'support_tickets'):
            await interaction.response.send_message(SO_STAFF, ephemeral=True)
            return
        if not 0 <= dias_atras <= 30:
            await interaction.response.send_message(
                '❌ Use de 0 (hoje) a 30 dias atrás.', ephemeral=True)
            return

        await interaction.response.defer(ephemeral=not publico)
        splits, mov = await database.run_db(database.get_extrato_do_dia, dias_atras)

        quando = {0: 'Hoje', 1: 'Ontem'}.get(dias_atras, f'{dias_atras} dias atrás')
        embed = discord.Embed(title=f'📊 Extrato — {quando}', color=cores.OURO)

        if not splits:
            embed.description = '_Nenhum evento depositado nesse dia._'
        else:
            linhas, loot_tot, rep_tot = [], 0, 0
            for s in splits:
                # Só o aprovado entra no fechamento: somar recusado/pendente
                # dobrava o "loot bruto" do dia (B-12).
                if s['status'] == 'approved':
                    loot_tot += s['loot']
                    rep_tot += s['reparo']
                # split que não foi aprovado aparece marcado — senão some no meio
                # dos outros e a soma do dia não bate com o que foi pago
                situacao = {'pending': 'esperando aprovação', 'rejected': 'recusado'}.get(s['status'], s['status'])
                marca = '' if s['status'] == 'approved' else f' ⚠️ {situacao}'
                hora = s['quando'].strftime('%H:%M') if s['quando'] else '--:--'
                linhas.append(
                    f'**{hora}** · {cortar(s["titulo"], 40)}{marca}\n'
                    f'`{s["players"]:2}x {fmt(s["por_player"])}` — loot {fmt(s["loot"])}'
                    + (f', reparo {fmt(s["reparo"])}' if s['reparo'] else '')
                    + f'\npor **{s["enviou"]}**')

            add_lista(embed, f'🎯 Eventos ({len(splits)})', linhas, orcamento=3000)

            # O que caiu na conta de verdade: a soma dos lançamentos de loot do dia. O
            # "valor por pessoa" é só uma média arredondada (BUG-D9).
            pago_tot = sum(m['total'] for m in mov if m['tipo'] == 'loot')
            guild = loot_tot - rep_tot - pago_tot
            embed.add_field(
                name='💰 Fechamento',
                value=(f'Loot bruto: **{fmt(loot_tot)}**\n'
                       f'Reparo: {fmt(rep_tot)}\n'
                       f'Pago aos players: {fmt(pago_tot)}\n'
                       f'**Ficou pra guild: {fmt(guild)}**'),
                inline=False)

        if mov:
            embed.add_field(
                name='📒 Movimentação do dia',
                value='\n'.join(
                    f'`{m["tipo"]:12}` {m["lancamentos"]:3} lanc. · '
                    f'{m["pessoas"]:2} pessoa(s) · **{fmt(m["total"])}**' for m in mov),
                inline=False)

        embed.set_footer(text='Pelo dia da aprovação, horário de Brasília · XnoMercy Guild')
        await interaction.followup.send(embed=embed, ephemeral=not publico)

    # ── /mover_todos ───────────────────────────────────────────────────────────
    @app_commands.command(name='mover_todos', description='Move todos os players de uma call para outra.')
    @app_commands.describe(
        origem ='Call de origem (onde estão os players)',
        destino='Call de destino (para onde vão)'
    )
    async def mover_todos(self, interaction: discord.Interaction, origem: discord.VoiceChannel, destino: discord.VoiceChannel):
        from permissions import has_permission
        # Apenas cargo Staff (e acima: Officer, Sub Officer, Vice Líder, Líder)
        if not has_permission(interaction.user, 'support_tickets'):
            await interaction.response.send_message(SO_STAFF, ephemeral=True)
            return
        # O bot só move quem a pessoa poderia mover com a mão: sem isto, quem não entra
        # numa call privada tirava todo mundo de lá pelo bot. Canal que ela não vê já
        # volta com move_members=False.
        sem = [f'**{c.name}**' for c in (origem, destino)
               if not c.permissions_for(interaction.user).move_members]
        if sem:
            await interaction.response.send_message(
                f'❌ Você não tem a permissão **Mover membros** em {" nem em ".join(sem)}. '
                'Peça para alguém que tenha usar o comando.', ephemeral=True)
            return

        members = list(origem.members)
        if not members:
            await interaction.response.send_message(
                f'❌ Nenhum player em **{origem.name}**. Escolha a call onde eles estão.', ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        # Resposta IMEDIATA antes de começar. Movendo em silêncio, o comando
        # parecia travado — e travado é indistinguível de quebrado pra quem está
        # esperando no meio de uma CTA.
        aviso = await interaction.followup.send(
            f'🔀 Movendo **{len(members)} player(s)** de **{origem.name}** → '
            f'**{destino.name}**…', ephemeral=True, wait=True)

        # Em paralelo, mas com freio. Um de cada vez, o Discord limita a taxa e
        # 30 players viravam minutos de espera — foi essa a "travada". De 5 em 5
        # a fila anda bem mais rápido sem estourar o limite (acima disso o
        # próprio discord.py começa a segurar as chamadas e não adianta nada).
        freio = asyncio.Semaphore(5)
        falhas = []

        async def mover(member):
            async with freio:
                try:
                    await member.move_to(destino)
                    return True
                except Exception as e:
                    # Motivo mais comum: a pessoa saiu da call no meio. Não é
                    # erro do comando, mas quem mandou precisa saber quem ficou.
                    print(f'[mover_todos] {member.display_name}: {e!r}', file=sys.stderr)
                    falhas.append(member.display_name)
                    return False

        resultados = await asyncio.gather(*(mover(m) for m in members))
        moved = sum(resultados)
        failed = len(falhas)

        msg = f'✅ **{moved} player(s)** movidos de **{origem.name}** → **{destino.name}**!'
        if failed:
            # Nome de quem ficou pra trás, não só a contagem: com o número
            # sozinho ainda sobra conferir a call na mão pra saber quem falta.
            nomes = ', '.join(falhas[:15])
            if failed > 15:
                nomes += f' e mais {failed - 15}'
            msg += (f'\n⚠️ **{failed}** não foram movidos: {nomes}\n'
                    '_Normalmente é quem saiu da call no meio. Se ainda faltar alguém, rode o comando de novo._')

        # Edita o aviso em vez de mandar outra mensagem, pra não duplicar.
        try:
            await aviso.edit(content=msg)
        except Exception as e:
            print(f'[mover_todos] não editei o aviso, mando outro: {e!r}', file=sys.stderr)
            await interaction.followup.send(msg, ephemeral=True)
        await _log(interaction.guild,
            f'🔀 **{interaction.user.display_name}** moveu **{moved} player(s)** de **{origem.name}** → **{destino.name}**')


async def setup(bot):
    await bot.add_cog(BankCog(bot))
