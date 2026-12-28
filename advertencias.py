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

Quem é o dono do nick vem do registro (/albion_register, /registrar), não do
apelido. Nick sem vínculo: o comando pergunta quem é antes de mandar a DM; pela
fila não tem quem responda, então a DM não sai e o resumo diz de quem foi.

Fila (advertencia_fila): o mesmo envio pedido de fora do Discord — o Oseias pede
pro Claude, que grava a linha com advertencia_fila.py (no container do bot) — e o que a
liderança confirma numa chamada de CTA (chamada.py), já com a pessoa de cada nick. A cada 30s o
bot tira da fila ANTES de enviar e grava o resumo de volta na linha, pra quem pediu
conferir. Se o bot reiniciar no meio, o pedido é retomado 10 min depois, só com quem
faltava: ninguém ganha falta nem DM em dobro.
"""
import asyncio
import difflib
import functools
import json
import re
import sys

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config
import database
from auto_purge import SEMELHANCA_MINIMA
from discord_utils import SEM_MENCOES, cortar, log_channel
from energy_notifications import _palavras
from permissions import is_financial, SO_LIDERANCA
from view_utils import LoggedView

LIMITE = 3          # 3 faltas = expulsão (regra anunciada em 02/12/2026)
PAUSA_DM = 1.0      # entre DMs, pra não bater no limite do Discord
VALIDADE_DIAS = 30  # cada advertência vale 30 dias (anunciado em 11/12/2026);
                    # o histórico fica no banco, só deixa de contar

# Só contam as advertências dos últimos 30 dias (mesmo número de VALIDADE_DIAS).
# O banco guarda em UTC; a data sai no horário de Brasília (falta das 22h é de hoje).
_ULTIMA = database._hora_brt_utc('MAX(created_at)')
_SQL_TODOS = f'''SELECT MIN(player), COUNT(*), {_ULTIMA} FROM advertencias
                WHERE created_at > NOW() - INTERVAL '30 days'
                GROUP BY LOWER(player) ORDER BY COUNT(*) DESC, MIN(player)'''
_SQL_UM = f'''SELECT MIN(player), COUNT(*), {_ULTIMA} FROM advertencias
             WHERE LOWER(player)=LOWER(%s) AND created_at > NOW() - INTERVAL '30 days'
             GROUP BY LOWER(player)'''
_SQL_CONTAR = """SELECT COUNT(*) FROM advertencias
                 WHERE LOWER(player)=LOWER(%s) AND created_at > NOW() - INTERVAL '30 days'"""


def separar_nicks(texto):
    """'a, b  c\\nd' -> ['a', 'b', 'c', 'd'], sem repetir (ignora maiúscula) e sem o
    "(2/3)" de quem copia os nomes do resumo."""
    vistos, saida = set(), []
    for n in re.split(r'[\s,;]+', re.sub(r'\(\d+/\d+\)', ' ', texto or '')):
        n = n.strip().lstrip('@')
        if n and n.lower() not in vistos:
            vistos.add(n.lower())
            saida.append(n)
    return saida


def achar_membro(membros, nick, vinculos):
    """(membro, candidatos). Só o registro diz de quem é o nick. Sem vínculo, membro é
    None e candidatos é quem tem esse nome no apelido (nome inteiro primeiro), pra
    liderança confirmar: antes ia no primeiro que tivesse a palavra, e a DM do "Lobo"
    caía no "[NM] Lobo Mau" (BUG-E2 e SEG-12, revisão de dezembro). Se ninguém tem o
    nome, quem tem um parecido: erro de digitação abria uma contagem nova (BUG-E5)."""
    alvo = (nick or '').strip().lower()
    if not alvo:
        return None, []
    membros = [m for m in membros if not m.bot]
    for m in membros:
        if vinculos.get(str(m.id), '').lower() == alvo:
            return m, []
    achados = [m for m in membros
               if alvo == (m.name or '').lower()
               or alvo in _palavras(m.nick) or alvo in _palavras(m.display_name)]
    achados.sort(key=lambda m: _palavras(m.nick or m.display_name) != {alvo})
    if achados:
        return None, achados
    por_nome = {}
    for m in membros:
        for nome in _palavras(m.nick or m.display_name) | {vinculos.get(str(m.id), '').lower()}:
            por_nome.setdefault(nome, []).append(m)
    parecidos = difflib.get_close_matches(alvo, por_nome, n=5, cutoff=SEMELHANCA_MINIMA)
    return None, list(dict.fromkeys(m for nome in parecidos for m in por_nome[nome]))


def personagem_de(membro, nick, vinculos):
    """Personagem de quem a liderança apontou: o do registro; sem registro, o nome do
    apelido, se for um só; senão, o nick como foi digitado."""
    if str(membro.id) in vinculos:
        return vinculos[str(membro.id)]
    palavras = _palavras(membro.nick or membro.display_name)
    if len(palavras) != 1 or nick.lower() in palavras:
        return nick
    return palavras.pop()


def texto_dm(numero, motivo):
    if numero >= LIMITE:
        # Na 3ª falta a pessoa sai: avisa pra tirar os itens do HO antes.
        linhas = [f'⛔ **{numero}ª ADVERTÊNCIA — XnoMercy**', '']
        if motivo:
            linhas.append(f'**Motivo:** {motivo}')
        linhas += [
            f'Você chegou a **{numero} de {LIMITE}** faltas no CTA.' if numero == LIMITE else
            f'Você já tem **{numero}** faltas no CTA, e o limite é **{LIMITE}**.',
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


def _passar_para(nick, player, discord_id):
    """A liderança disse de quem é a última falta deste nick: passa pra contagem
    dessa pessoa. Devolve quantas ela tem agora, ou None se a falta já foi removida."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute('''UPDATE advertencias SET player=%s, discord_id=%s WHERE id = (
                       SELECT id FROM advertencias WHERE LOWER(player)=LOWER(%s) AND discord_id=''
                       AND created_at > NOW() - INTERVAL '30 days'
                       ORDER BY created_at DESC, id DESC LIMIT 1)''', (player, discord_id, nick))
        if not c.rowcount:
            return None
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
    """Apaga a advertência mais recente do nick. Devolve quantas sobraram, ou None se não
    tinha nenhuma valendo: a vencida é histórico e não se apaga (BUG-E5)."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        _criar_tabela(c)
        c.execute('''DELETE FROM advertencias WHERE id = (
                       SELECT id FROM advertencias WHERE LOWER(player)=LOWER(%s)
                       AND created_at > NOW() - INTERVAL '30 days'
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
        done_at TIMESTAMP, donos TEXT DEFAULT '')''')


def por_na_fila(c, donos, motivo, autor):
    """Pede as advertências na transação de quem chamou. donos: {nick: id no Discord, ou ''}."""
    c.execute('INSERT INTO advertencia_fila (nicks, motivo, autor, donos) VALUES (%s,%s,%s,%s)',
              (', '.join(donos), motivo, autor, json.dumps(donos, ensure_ascii=False)))


def _criar_tabelas():
    """As duas tabelas, ao ligar o bot (como o regear faz no cog_load). Antes,
    "advertencias" só nascia na 1ª advertência, e a restauração do backup num
    banco novo recusava por falta dela (BUG-E1, revisão de dezembro)."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        _criar_tabela(c)
        _criar_fila(c)
        c.execute("ALTER TABLE advertencia_fila ADD COLUMN IF NOT EXISTS donos TEXT DEFAULT ''")
        conn.commit()
    finally:
        database.release(conn)


def _tirar_da_fila():
    """(id, {nick: id no Discord ou ''}, motivo, autor, já gravados) do pedido mais antigo,
    marcado 'enviando'. None se a fila está vazia. O id só vem na chamada de CTA.

    Pega também o que ficou em 'enviando' porque o bot reiniciou no meio (BUG-E6). Só
    10 min depois de começar: no deploy o bot antigo fica uns segundos no ar e pode
    estar terminando o envio. E só até 1 dia depois do pedido, pra não mandar DM de uma
    falta que já passou. "Já gravados" são os nicks deste pedido que ganharam a falta
    antes do reinício. Enquanto envia, done_at guarda a hora em que começou."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        _criar_tabela(c)
        _criar_fila(c)
        c.execute('''SELECT id, nicks, motivo, COALESCE(NULLIF(autor, ''), 'fila'), status, donos FROM advertencia_fila
                     WHERE status='pendente'
                        OR (status='enviando' AND created_at > NOW() - INTERVAL '1 day'
                            AND COALESCE(done_at, created_at) < NOW() - INTERVAL '10 minutes')
                     ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED''')
        row = c.fetchone()
        ja = []
        if row:
            nicks = json.loads(row[5]) if row[5] else dict.fromkeys(separar_nicks(row[1]), '')
            c.execute("UPDATE advertencia_fila SET status='enviando', done_at=NOW() WHERE id=%s", (row[0],))
            if row[4] == 'enviando':
                c.execute('''SELECT player FROM advertencias WHERE motivo=%s AND autor=%s AND created_at >=
                               (SELECT created_at FROM advertencia_fila WHERE id=%s) ORDER BY id''',
                          (row[2], row[3], row[0]))
                do_pedido = {n.lower() for n in nicks}
                ja = [p for (p,) in c.fetchall() if p.lower() in do_pedido]
        conn.commit()
        return (row[0], nicks, *row[2:4], ja) if row else None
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


async def _mandar_dm(membro, total, motivo):
    """True se a DM chegou."""
    try:
        await membro.send(texto_dm(total, motivo), allowed_mentions=SEM_MENCOES)
        return True
    except discord.Forbidden:
        pass        # DM fechada
    except Exception as e:
        print(f'[advertencia] erro DM {membro.display_name}: {e!r}', file=sys.stderr)
    return False


class QuemEView(LoggedView):
    """Nick sem vínculo no registro: a liderança diz quem é, e só então a DM sai."""

    def __init__(self, duvidas, vinculos, motivo):
        super().__init__(timeout=600)
        self.vinculos, self.motivo = vinculos, motivo
        for nick, candidatos in duvidas:
            opcoes = []
            for m in candidatos[:25]:
                dele = vinculos.get(str(m.id))
                opcoes.append(discord.SelectOption(
                    label=cortar(m.display_name, 100), value=str(m.id),
                    description=f'No registro: {dele}' if dele else 'Sem registro'))
            sel = discord.ui.Select(placeholder=cortar(f'Quem é {nick}?', 100), options=opcoes)
            sel.callback = functools.partial(self._escolheu, sel, nick, candidatos)
            self.add_item(sel)

    async def _escolheu(self, sel, nick, candidatos, interaction):
        await interaction.response.defer(ephemeral=True)
        if sel.disabled:
            return              # segundo clique: a DM já saiu
        sel.disabled = True
        membro = next(m for m in candidatos if str(m.id) == interaction.data['values'][0])
        player = personagem_de(membro, nick, self.vinculos)
        try:
            total = await database.run_db(_passar_para, nick, player, str(membro.id))
        except Exception as e:
            sel.disabled = False
            print(f'[advertencia] erro ao passar {nick} para {player}: {e!r}', file=sys.stderr)
            await interaction.followup.send(
                f'❌ Não consegui gravar agora (falha no banco). A DM de **{nick}** não foi enviada. '
                'Escolha de novo em instantes.', ephemeral=True)
            return
        if total is None:
            await interaction.followup.send(
                f'ℹ️ A falta de **{nick}** já tinha sido removida. Não mandei DM.', ephemeral=True)
            return
        foi = await _mandar_dm(membro, total, self.motivo)
        await interaction.edit_original_response(view=self)
        msg = (f'🔎 **{nick}** é {membro.display_name}. Falta de **{player}** ({total}/{LIMITE}), '
               + ('DM enviada.' if foi else 'DM fechada: não recebeu.'))
        await interaction.followup.send(msg, ephemeral=True)
        await log_channel(interaction.guild, f'{msg}\nPor: {interaction.user.display_name}')


class AdvertenciasCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._tabelas_ok = False

    async def _garantir_tabelas(self):
        if not self._tabelas_ok:
            await database.run_db(_criar_tabelas)
            self._tabelas_ok = True

    async def cog_load(self):
        try:
            await self._garantir_tabelas()
        except Exception as e:
            # Banco fora ao ligar: a fila tenta de novo na volta dela.
            print(f'[advertencia] tabelas não criadas ao ligar: {e!r}', file=sys.stderr)
        self.checar_fila.start()

    async def cog_unload(self):
        self.checar_fila.cancel()

    @tasks.loop(seconds=30)
    async def checar_fila(self):
        try:
            await self._garantir_tabelas()
            pedido = await database.run_db(_tirar_da_fila)
        except Exception as e:
            print(f'[advertencia] fila: {e!r}', file=sys.stderr)
            return
        if not pedido:
            return
        pedido_id, nicks, motivo, autor, ja = pedido
        guild = config.get_home_guild(self.bot)
        if guild is None:
            await database.run_db(_fechar_pedido, pedido_id,
                                  '❌ Não achei o servidor da guild; nada enviado. Confira se o bot está nele '
                                  'e peça de novo.')
            return
        gravados = {p.lower() for p in ja}
        lista = [n for n in nicks if n.lower() not in gravados]
        # Erro solto aqui pararia o tasks.loop de vez — a fila nunca mais andaria.
        try:
            partes = []
            if ja:
                partes.append(f'🔁 O bot reiniciou no meio deste pedido ({motivo}). Já estavam gravadas, e não '
                              f'repeti: {", ".join(ja)}. Confira se a DM de **{ja[-1]}** chegou.')
                await log_channel(guild, _cortar(partes[0]))
            if lista:
                resumo, duvidas, _ = await self.aplicar(guild, lista, motivo, autor, nicks)
                partes.append(resumo)
                if duvidas:
                    partes.append('Para a DM sair: tire a falta com `/advertencia_remover` e dê de novo '
                                  'com `/advertencia`, que pergunta quem é.')
            resumo = '\n'.join(partes)
        except Exception as e:
            print(f'[advertencia] pedido {pedido_id}: {e!r}', file=sys.stderr)
            resumo = ('❌ Erro no meio do envio (o motivo está no log do bot). '
                      'Confira /advertencias antes de pedir de novo.')
        try:
            await database.run_db(_fechar_pedido, pedido_id, resumo)
        except Exception as e:
            print(f'[advertencia] fechar pedido {pedido_id}: {e!r}', file=sys.stderr)

    @checar_fila.before_loop
    async def _antes_da_fila(self):
        await self.bot.wait_until_ready()

    async def aplicar(self, guild, lista, motivo, autor, donos=None):
        """Grava uma falta por nick e manda a DM a quem o registro diz que é, ou a quem veio
        em `donos` ({nick: id no Discord}). Devolve (resumo, dúvidas, vínculos); o resumo
        também vai pro canal de logs, e dúvidas é [(nick, candidatos)] de quem ficou sem DM."""
        # Antes de gravar: sem saber quem é quem, nada é gravado nem enviado.
        vinculos = await database.run_db(database.personagens_vinculados)
        membros = guild.members if guild else []
        enviados, sem_dm, nao_achados, no_limite, erros = [], [], [], [], []
        duvidas, sem_vinculo = [], []
        for i, nick in enumerate(lista):
            dono = (donos or {}).get(nick)
            membro, candidatos = ((discord.utils.get(membros, id=int(dono)), []) if dono
                                  else achar_membro(membros, nick, vinculos))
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
            if candidatos:
                duvidas.append((nick, candidatos))
                sem_vinculo.append(f'{rotulo}, pode ser ' + ' ou '.join(m.display_name for m in candidatos[:5]))
                continue
            if not membro:
                nao_achados.append(rotulo)
                continue
            if i:
                await asyncio.sleep(PAUSA_DM)
            (enviados if await _mandar_dm(membro, total, motivo) else sem_dm).append(rotulo)

        partes = [f'⚠️ **Advertência** — {motivo}', f'Registradas: {len(lista) - len(erros)} de {len(lista)}']
        if enviados:
            partes.append(f'✅ DM enviada ({len(enviados)}): ' + ', '.join(enviados))
        if sem_dm:
            partes.append(f'📪 DM fechada ({len(sem_dm)}): ' + ', '.join(sem_dm))
        if sem_vinculo:
            partes.append(f'🔎 Sem vínculo no registro, DM NÃO enviada ({len(sem_vinculo)}): '
                          + '; '.join(sem_vinculo))
        if nao_achados:
            partes.append(f'❓ Não achei no Discord ({len(nao_achados)}): ' + ', '.join(nao_achados))
        if no_limite:
            partes.append(f'⛔ Chegaram a {LIMITE} faltas: ' + ', '.join(no_limite))
        if erros:
            partes.append(f'❌ Erro ao gravar, não contou ({len(erros)}). Peça de novo só para: '
                          + ', '.join(erros))
        resumo = _cortar('\n'.join(partes))
        await log_channel(guild, _cortar(f'{resumo}\nPor: {autor}'))
        return resumo, duvidas, vinculos

    @app_commands.command(name='advertencia',
                          description='[LÍDER] Dá advertência e manda DM só para os nicks informados.')
    @app_commands.describe(
        nicks='Nicks do jogo, separados por vírgula ou espaço',
        motivo='Ex.: Não pingou no mass do CTA FULL PUSH (02/12)')
    async def advertencia(self, interaction: discord.Interaction, nicks: str, motivo: str):
        await interaction.response.defer(ephemeral=True)
        if not is_financial(interaction.user):
            await interaction.followup.send(SO_LIDERANCA, ephemeral=True)
            return
        lista = separar_nicks(nicks)
        if not lista:
            await interaction.followup.send(
                '❌ Nenhum nick informado. Escreva os nicks separados por vírgula ou espaço.', ephemeral=True)
            return
        resumo, duvidas, vinculos = await self.aplicar(interaction.guild, lista, motivo,
                                                       interaction.user.display_name)
        await interaction.followup.send(resumo, ephemeral=True)
        for i in range(0, len(duvidas), 5):         # o Discord aceita 5 listas por mensagem
            await interaction.followup.send(
                '🔎 **Quem é?** A falta já foi gravada; escolha a pessoa para eu mandar a DM. '
                'Se não for nenhuma delas, é só ignorar.\n'
                'Para eu não perguntar de novo, registre a pessoa com `/registrar`.',
                view=QuemEView(duvidas[i:i + 5], vinculos, motivo), ephemeral=True)

    @app_commands.command(name='advertencias', description='[LÍDER] Mostra quantas advertências cada um tem.')
    @app_commands.describe(nick='Nick do jogo (vazio = todos)')
    async def advertencias(self, interaction: discord.Interaction, nick: str = None):
        await interaction.response.defer(ephemeral=True)
        if not is_financial(interaction.user):
            await interaction.followup.send(SO_LIDERANCA, ephemeral=True)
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
            await interaction.followup.send(SO_LIDERANCA, ephemeral=True)
            return
        resto = await database.run_db(_remover_ultima, nick.strip())
        if resto is None:
            await interaction.followup.send(
                f'{nick} não tem advertência valendo (cada uma dura {VALIDADE_DIAS} dias).', ephemeral=True)
            return
        msg = f'✅ Removida a última advertência de **{nick}**. Agora: {resto}/{LIMITE}.'
        await interaction.followup.send(msg, ephemeral=True)
        await log_channel(interaction.guild, f'{msg} Por: {interaction.user.display_name}')


async def setup(bot):
    await bot.add_cog(AdvertenciasCog(bot))
