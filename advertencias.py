"""
Advertências de CTA (03/12/2026).

Regra da reestruturação: está ON no jogo, tem que participar do CTA; 3 faltas =
expulsão (11/12: na 3ª a DM dá 24h pra tirar os itens do HO; cada advertência
vale 30 dias). A liderança cruzava a lista de online do jogo com os pings do mass e
precisava avisar SÓ quem faltou — o broadcast do site só manda pra todos ou por
cargo. Aqui:

- /advertencia nicks motivo   grava uma falta por nick e manda DM com a contagem
- /advertencias [nick]        mostra quantas cada um tem
- /advertencia_remover nick   tira a última de um nick (lançou errado)

A falta é gravada mesmo quando o bot não acha a pessoa no Discord ou a DM está
fechada: a contagem é do nick do jogo, e a resposta diz quem não recebeu.

Fila (advertencia_fila): o mesmo envio pedido de fora do Discord — o Oseias pede
pro Claude, que grava a linha com advertencia_fila.py (railway run). A cada 30s o
bot tira da fila ANTES de enviar (reiniciar no meio não manda DM em dobro) e
grava o resumo de volta na linha, pra quem pediu conferir.
"""
import asyncio
import re
import sys

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
import database
from discord_utils import SEM_MENCOES, log_channel
from energy_notifications import _palavras
from permissions import is_financial

LIMITE = 3          # 3 faltas = expulsão (regra anunciada em 02/12/2026)
PAUSA_DM = 1.0      # entre DMs, pra não bater no limite do Discord
VALIDADE_DIAS = 30  # cada advertência vale 30 dias (anunciado em 11/12/2026);
                    # o histórico fica no banco, só deixa de contar

# Só contam as advertências dos últimos 30 dias (mesmo número de VALIDADE_DIAS).
_SQL_TODOS = '''SELECT MIN(player), COUNT(*), MAX(created_at) FROM advertencias
                WHERE created_at > NOW() - INTERVAL '30 days'
                GROUP BY LOWER(player) ORDER BY COUNT(*) DESC, MIN(player)'''
_SQL_UM = '''SELECT MIN(player), COUNT(*), MAX(created_at) FROM advertencias
             WHERE LOWER(player)=LOWER(%s) AND created_at > NOW() - INTERVAL '30 days'
             GROUP BY LOWER(player)'''
_SQL_CONTAR = """SELECT COUNT(*) FROM advertencias
                 WHERE LOWER(player)=LOWER(%s) AND created_at > NOW() - INTERVAL '30 days'"""


def separar_nicks(texto):
    """'a, b  c\\nd' -> ['a', 'b', 'c', 'd'], sem repetir (ignora maiúscula)."""
    vistos, saida = set(), []
    for n in re.split(r'[\s,;]+', texto or ''):
        n = n.strip().lstrip('@')
        if n and n.lower() not in vistos:
            vistos.add(n.lower())
            saida.append(n)
    return saida


def achar_membro(membros, nick):
    """Mesmo critério da cobrança de energia: palavra inteira do nick, sem tags
    [..] e sem emoji; prefere quem tem apelido no servidor."""
    alvo = (nick or '').strip().lower()
    if not alvo:
        return None
    achados = [m for m in membros
               if not m.bot and (alvo == (m.name or '').lower()
                                 or alvo in _palavras(m.nick) or alvo in _palavras(m.display_name))]
    achados.sort(key=lambda m: not m.nick)
    return achados[0] if achados else None


def texto_dm(numero, motivo):
    if numero >= LIMITE:
        # Na 3ª falta a pessoa sai: avisa pra tirar os itens do HO antes.
        linhas = [f'⛔ **{numero}ª ADVERTÊNCIA — XnoMercy**', '']
        if motivo:
            linhas.append(f'**Motivo:** {motivo}')
        linhas += [
            f'Você chegou a **{numero} de {LIMITE}** faltas no CTA.',
            '',
            '📦 **Retire seus itens do HO em até 24 horas.**',
            'Depois desse prazo você será **expulso da guild**.',
            '',
            'Se teve algum motivo, chama a staff no Discord.',
        ]
        return '\n'.join(linhas)
    linhas = [f'⚠️ **{numero}ª ADVERTÊNCIA — XnoMercy**', '']
    if motivo:
        linhas.append(f'**Motivo:** {motivo}')
    linhas += [
        '**Regra:** está ON no jogo, tem que participar do CTA. '
        f'{LIMITE} faltas = expulsão.',
        f'Você está com **{numero} de {LIMITE}**. Cada advertência vale {VALIDADE_DIAS} dias.',
        '',
        'Se teve algum motivo, chama a staff no Discord. Bora junto no próximo! 💪',
    ]
    return '\n'.join(linhas)


# ── Banco (roda via database.run_db) ─────────────────────────────────────────
def _criar_tabela(c):
    c.execute('''CREATE TABLE IF NOT EXISTS advertencias (
        id SERIAL PRIMARY KEY, player TEXT NOT NULL, discord_id TEXT DEFAULT '',
        motivo TEXT DEFAULT '', autor TEXT DEFAULT '',
        created_at TIMESTAMP NOT NULL DEFAULT NOW())''')


def _registrar(player, discord_id, motivo, autor):
    """Grava a falta e devolve quantas o nick tem agora."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        _criar_tabela(c)
        c.execute('INSERT INTO advertencias (player, discord_id, motivo, autor) VALUES (%s,%s,%s,%s)',
                  (player, discord_id, motivo, autor))
        c.execute(_SQL_CONTAR, (player,))
        total = c.fetchone()[0]
        conn.commit()
        return total
    finally:
        database.release(conn)


def _listar(player=None):
    """[(player, total, ultima_data)] — de um nick, ou de todos (mais faltas primeiro)."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        _criar_tabela(c)
        conn.commit()
        if player:
            c.execute(_SQL_UM, (player,))
        else:
            c.execute(_SQL_TODOS)
        return c.fetchall()
    finally:
        database.release(conn)


def _remover_ultima(player):
    """Apaga a advertência mais recente do nick. Devolve quantas sobraram, ou None se não tinha."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        _criar_tabela(c)
        c.execute('''DELETE FROM advertencias WHERE id = (
                       SELECT id FROM advertencias WHERE LOWER(player)=LOWER(%s)
                       ORDER BY created_at DESC, id DESC LIMIT 1) RETURNING id''', (player,))
        apagou = c.fetchone()
        c.execute(_SQL_CONTAR, (player,))
        resto = c.fetchone()[0]
        conn.commit()
        return resto if apagou else None
    finally:
        database.release(conn)


def _criar_fila(c):
    c.execute('''CREATE TABLE IF NOT EXISTS advertencia_fila (
        id SERIAL PRIMARY KEY, nicks TEXT NOT NULL, motivo TEXT DEFAULT '',
        autor TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'pendente',
        resumo TEXT DEFAULT '', created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        done_at TIMESTAMP)''')


def _criar_tabelas():
    """As duas tabelas, ao ligar o bot (como o regear faz no cog_load). Antes,
    "advertencias" só nascia na 1ª advertência, e a restauração do backup num
    banco novo recusava por falta dela (BUG-E1, revisão de dezembro)."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        _criar_tabela(c)
        _criar_fila(c)
        conn.commit()
    finally:
        database.release(conn)


def _tirar_da_fila():
    """(id, nicks, motivo, autor) do pedido mais antigo, já marcado 'enviando'.
    None se a fila está vazia."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        _criar_fila(c)
        c.execute('''SELECT id, nicks, motivo, autor FROM advertencia_fila
                     WHERE status='pendente' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED''')
        row = c.fetchone()
        if row:
            c.execute("UPDATE advertencia_fila SET status='enviando' WHERE id=%s", (row[0],))
        conn.commit()
        return tuple(row) if row else None
    finally:
        database.release(conn)


def _fechar_pedido(pedido_id, resumo):
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute("UPDATE advertencia_fila SET status='feito', resumo=%s, done_at=NOW() WHERE id=%s",
                  (resumo, pedido_id))
        conn.commit()
    finally:
        database.release(conn)


def _cortar(texto, limite=1900):
    return texto if len(texto) <= limite else texto[:limite - 20] + '\n… (cortado)'


class AdvertenciasCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        try:
            await database.run_db(_criar_tabelas)
        except Exception as e:
            # Banco fora ao ligar: cada função cria a sua tabela quando roda.
            print(f'[advertencia] tabelas não criadas ao ligar: {e!r}', file=sys.stderr)
        self.checar_fila.start()

    async def cog_unload(self):
        self.checar_fila.cancel()

    @tasks.loop(seconds=30)
    async def checar_fila(self):
        try:
            pedido = await database.run_db(_tirar_da_fila)
        except Exception as e:
            print(f'[advertencia] fila: {e!r}', file=sys.stderr)
            return
        if not pedido:
            return
        pedido_id, nicks, motivo, autor = pedido
        guild = config.get_home_guild(self.bot)
        if guild is None:
            await database.run_db(_fechar_pedido, pedido_id, '❌ Servidor não encontrado; nada enviado.')
            return
        # Erro solto aqui pararia o tasks.loop de vez — a fila nunca mais andaria.
        try:
            resumo = await self.aplicar(guild, separar_nicks(nicks), motivo, autor or 'fila')
        except Exception as e:
            print(f'[advertencia] pedido {pedido_id}: {e!r}', file=sys.stderr)
            resumo = f'❌ Erro no meio do envio ({e!r}). Confira /advertencias antes de pedir de novo.'
        try:
            await database.run_db(_fechar_pedido, pedido_id, resumo)
        except Exception as e:
            print(f'[advertencia] fechar pedido {pedido_id}: {e!r}', file=sys.stderr)

    @checar_fila.before_loop
    async def _antes_da_fila(self):
        await self.bot.wait_until_ready()

    async def aplicar(self, guild, lista, motivo, autor):
        """Grava uma falta por nick, manda a DM e devolve o resumo (também vai pro canal de logs)."""
        membros = guild.members if guild else []
        enviados, sem_dm, nao_achados, no_limite, erros = [], [], [], [], []
        for i, nick in enumerate(lista):
            membro = achar_membro(membros, nick)
            try:
                total = await database.run_db(_registrar, nick, str(membro.id) if membro else '',
                                              motivo, autor)
            except Exception as e:
                erros.append(nick)
                print(f'[advertencia] erro ao gravar {nick}: {e!r}', file=sys.stderr)
                continue
            rotulo = f'{nick} ({total}/{LIMITE})'
            if total >= LIMITE:
                no_limite.append(rotulo)
            if not membro:
                nao_achados.append(rotulo)
                continue
            if i:
                await asyncio.sleep(PAUSA_DM)
            try:
                await membro.send(texto_dm(total, motivo), allowed_mentions=SEM_MENCOES)
                enviados.append(rotulo)
            except discord.Forbidden:
                sem_dm.append(rotulo)
            except Exception as e:
                sem_dm.append(rotulo)
                print(f'[advertencia] erro DM {nick}: {e!r}', file=sys.stderr)

        partes = [f'⚠️ **Advertência** — {motivo}', f'Registradas: {len(lista) - len(erros)} de {len(lista)}']
        if enviados:
            partes.append(f'✅ DM enviada ({len(enviados)}): ' + ', '.join(enviados))
        if sem_dm:
            partes.append(f'📪 DM fechada ({len(sem_dm)}): ' + ', '.join(sem_dm))
        if nao_achados:
            partes.append(f'❓ Não achei no Discord ({len(nao_achados)}): ' + ', '.join(nao_achados))
        if no_limite:
            partes.append(f'⛔ Chegaram a {LIMITE} faltas: ' + ', '.join(no_limite))
        if erros:
            partes.append('❌ Erro ao gravar (não contou): ' + ', '.join(erros))
        resumo = _cortar('\n'.join(partes))
        await log_channel(guild, _cortar(f'{resumo}\nPor: {autor}'))
        return resumo

    @app_commands.command(name='advertencia',
                          description='[LÍDER] Dá advertência e manda DM só para os nicks informados.')
    @app_commands.describe(
        nicks='Nicks do jogo, separados por vírgula ou espaço',
        motivo='Ex.: Não pingou no mass do CTA FULL PUSH (02/12)')
    async def advertencia(self, interaction: discord.Interaction, nicks: str, motivo: str):
        await interaction.response.defer(ephemeral=True)
        if not is_financial(interaction.user):
            await interaction.followup.send('❌ Apenas Líder ou Vice Líder.', ephemeral=True)
            return
        lista = separar_nicks(nicks)
        if not lista:
            await interaction.followup.send('❌ Nenhum nick informado.', ephemeral=True)
            return
        resumo = await self.aplicar(interaction.guild, lista, motivo, interaction.user.display_name)
        await interaction.followup.send(resumo, ephemeral=True)

    @app_commands.command(name='advertencias', description='[LÍDER] Mostra quantas advertências cada um tem.')
    @app_commands.describe(nick='Nick do jogo (vazio = todos)')
    async def advertencias(self, interaction: discord.Interaction, nick: str = None):
        await interaction.response.defer(ephemeral=True)
        if not is_financial(interaction.user):
            await interaction.followup.send('❌ Apenas Líder ou Vice Líder.', ephemeral=True)
            return
        linhas = await database.run_db(_listar, (nick or '').strip() or None)
        if not linhas:
            await interaction.followup.send('Nenhuma advertência registrada.', ephemeral=True)
            return
        texto = '\n'.join(f'{"⛔" if n >= LIMITE else "⚠️"} {p}: **{n}/{LIMITE}** (última {d:%d/%m})'
                          for p, n, d in linhas)
        await interaction.followup.send(_cortar(texto), ephemeral=True)

    @app_commands.command(name='advertencia_remover',
                          description='[LÍDER] Tira a última advertência de um nick (lançada por engano).')
    @app_commands.describe(nick='Nick do jogo')
    async def advertencia_remover(self, interaction: discord.Interaction, nick: str):
        await interaction.response.defer(ephemeral=True)
        if not is_financial(interaction.user):
            await interaction.followup.send('❌ Apenas Líder ou Vice Líder.', ephemeral=True)
            return
        resto = await database.run_db(_remover_ultima, nick.strip())
        if resto is None:
            await interaction.followup.send(f'{nick} não tem advertência.', ephemeral=True)
            return
        msg = f'✅ Removida a última advertência de **{nick}**. Agora: {resto}/{LIMITE}.'
        await interaction.followup.send(msg, ephemeral=True)
        await log_channel(interaction.guild, f'{msg} Por: {interaction.user.display_name}')


async def setup(bot):
    await bot.add_cog(AdvertenciasCog(bot))
