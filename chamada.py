"""
Chamada do CTA (28/12/2026).

Quem está online na hora do mass tem que ir, e 3 faltas são expulsão. Até aqui a liderança
conferia à mão quem faltou e digitava nick por nick no /advertencia. Agora:

1. Na hora de um evento com "CTA" no título, o bot põe no tópico o botão "Fazer chamada".
   O /chamada faz o mesmo em qualquer evento: nem todo CTA diz isso no título.
2. Quem organiza entra na call e clica. O bot anota quem está nela, e o clique seguinte
   soma quem chegou: basta ter aparecido em um deles.
3. O resultado vai para o canal de logs. Um Líder ou Vice clica em "Conferir faltas", marca
   quem leva advertência e confirma. Só então o pedido entra na fila de advertencias.py.

O bot não sabe quem estava online no jogo, por isso nunca adverte sozinho. E quem está na
guild sem registro aparece com esse aviso: pode ter ido, e o bot não tem como ligar os nomes.
"""
import asyncio
import functools
import json
import re
import sys
from collections import namedtuple
from datetime import datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands

import advertencias
import config
import cores
import database
from advertencias import LIMITE
from auto_purge import FALTA_LIGAR
from discord_utils import BANCO_FORA, LIM_DESCRICAO, LIM_TITULO, SEM_MENCOES, caber, cortar, sem_derrubar
from permissions import SO_LIDERANCA, SO_PUXADOR, is_financial, is_member
from scheduled_events import BRT, HORAS_PARA_ENCERRAR, hora_do_evento, inicio_do_evento, pode_organizar
from view_utils import LoggedView

ABRE_ANTES = timedelta(minutes=30)
FECHA_DEPOIS = timedelta(hours=HORAS_PARA_ENCERRAR)
POR_LISTA = 25              # limites do Discord: 25 nomes por lista, e 5 linhas por mensagem,
LISTAS_POR_PAGINA = 4       # uma delas para os botões
NOMES_NO_RESUMO = 60

JA_CONFERIDA = '❌ A liderança já conferiu esta chamada. Se faltou alguém, use `/advertencia`.'

# Quem pode levar advertência. dono: id no Discord ('' = sem registro); total: faltas que valem hoje.
Falta = namedtuple('Falta', 'nick dono inscrito total detalhe')


def eh_cta(titulo):
    return bool(re.search(r'\bctas?\b', titulo or '', re.IGNORECASE))


def motivo_da_falta(event):
    hora = inicio_do_evento(event)
    return f'Não foi ao CTA de {hora:%d/%m} ({hora:%H:%M})'


def _advertencias(n):
    return 'sem advertência' if not n else f'{n} advertência' + ('s' if n > 1 else '')


# ── Banco (roda via database.run_db) ─────────────────────────────────────────
_CAMPOS = ('event_id', 'presentes', 'inscritos', 'outra_call', 'feita_por', 'nome_call', 'feita_em',
           'mensagem_id', 'conferida_por', 'conferida_em')
_LER = ', '.join(database._hora_brt_utc(c) if c.endswith('_em') else c for c in _CAMPOS)


def _criar_tabelas():
    conn = database.get_connection()
    try:
        conn.cursor().execute('''CREATE TABLE IF NOT EXISTS chamadas (
            event_id INTEGER PRIMARY KEY, pedida_em TIMESTAMP,
            presentes TEXT NOT NULL DEFAULT '[]', inscritos TEXT NOT NULL DEFAULT '[]',
            outra_call TEXT NOT NULL DEFAULT '{}', feita_por TEXT NOT NULL DEFAULT '',
            nome_call TEXT NOT NULL DEFAULT '', feita_em TIMESTAMP, mensagem_id TEXT NOT NULL DEFAULT '',
            conferida_por TEXT NOT NULL DEFAULT '', conferida_em TIMESTAMP, faltas INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT NOW())''')
        conn.commit()
    finally:
        database.release(conn)


def _chamada(linha):
    if linha is None:
        return None
    ch = dict(zip(_CAMPOS, linha))
    for campo in ('presentes', 'inscritos', 'outra_call'):
        ch[campo] = json.loads(ch[campo])
    return ch


def _marcar_pedida(event_id):
    """True só na primeira vez: o botão entra no tópico uma vez, mesmo se o bot reiniciar."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute('''INSERT INTO chamadas (event_id, pedida_em) VALUES (%s, NOW())
                     ON CONFLICT (event_id) DO UPDATE SET pedida_em = NOW()
                     WHERE chamadas.pedida_em IS NULL AND chamadas.conferida_em IS NULL
                     RETURNING event_id''', (event_id,))
        primeira = c.fetchone() is not None
        conn.commit()
        return primeira
    finally:
        database.release(conn)


def _desmarcar_pedida(event_id):
    conn = database.get_connection()
    try:
        conn.cursor().execute('UPDATE chamadas SET pedida_em = NULL WHERE event_id=%s', (event_id,))
        conn.commit()
    finally:
        database.release(conn)


def _somar(event_id, na_call, outra_call, inscritos, quem, nome_call):
    """Junta quem está na call agora com quem já tinha aparecido. None se já foi conferida."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute('INSERT INTO chamadas (event_id) VALUES (%s) ON CONFLICT DO NOTHING', (event_id,))
        c.execute('SELECT presentes, outra_call, conferida_em FROM chamadas WHERE event_id=%s FOR UPDATE', (event_id,))
        presentes, outra, conferida_em = c.fetchone()
        if conferida_em:
            return None
        c.execute(f'''UPDATE chamadas SET presentes=%s, outra_call=%s, inscritos=%s, feita_por=%s, nome_call=%s,
                      feita_em=NOW() WHERE event_id=%s RETURNING {_LER}''',
                  (json.dumps(sorted(set(json.loads(presentes)) | set(na_call))),
                   json.dumps({**json.loads(outra), **outra_call}, ensure_ascii=False),
                   json.dumps(sorted(inscritos)), quem, nome_call, event_id))
        chamada = _chamada(c.fetchone())
        conn.commit()
        return chamada
    finally:
        database.release(conn)


def _guardar_mensagem(event_id, mensagem_id):
    conn = database.get_connection()
    try:
        conn.cursor().execute('UPDATE chamadas SET mensagem_id=%s WHERE event_id=%s', (mensagem_id, event_id))
        conn.commit()
    finally:
        database.release(conn)


def _da_mensagem(mensagem_id):
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute(f'SELECT {_LER} FROM chamadas WHERE mensagem_id=%s', (mensagem_id,))
        return _chamada(c.fetchone())
    finally:
        database.release(conn)


def _fechar(event_id, quem, donos, motivo):
    """Fecha a chamada e põe as advertências na fila, juntas ou nenhuma. Quem apareceu na call
    depois que a tela abriu fica de fora. Devolve (chamada, quantas saíram), ou None se outra
    pessoa já fechou."""
    conn = database.get_connection()
    try:
        c = conn.cursor()
        c.execute('SELECT presentes FROM chamadas WHERE event_id=%s AND conferida_em IS NULL FOR UPDATE', (event_id,))
        aberta = c.fetchone()
        if aberta is None:
            return None
        vieram = set(json.loads(aberta[0]))
        donos = {nick: dono for nick, dono in donos.items() if dono not in vieram}
        c.execute(f'''UPDATE chamadas SET conferida_por=%s, conferida_em=NOW(), faltas=%s
                      WHERE event_id=%s RETURNING {_LER}''', (quem, len(donos), event_id))
        chamada = _chamada(c.fetchone())
        if donos:
            advertencias.por_na_fila(c, donos, motivo, quem)
        conn.commit()
        return chamada, len(donos)
    finally:
        database.release(conn)


# ── Quem faltou ──────────────────────────────────────────────────────────────
def _nome_no_jogo(membro, vinculos):
    apelido = re.sub(r'\[[^\]]*\]', '', membro.display_name).strip() or membro.display_name
    return advertencias.personagem_de(membro, apelido, vinculos)


def quem_faltou(chamada, membros, vinculos, sem_registro, contagem):
    """[Falta]: primeiro quem se inscreveu e não veio, depois o resto da guild, em ordem alfabética.

    contagem: {nick minúsculo: (advertências valendo, data da última)}."""
    vieram, inscritos, outra = set(chamada['presentes']), set(chamada['inscritos']), chamada['outra_call']
    nicks = {str(m.id): _nome_no_jogo(m, vinculos) for m in membros if not m.bot and is_member(m)}
    # Pelo nome também: quem tem duas contas no Discord e veio com uma não faltou.
    usados = {nick.lower() for uid, nick in nicks.items() if uid in vieram}
    faltas = []
    for uid, nick in [*sorted(nicks.items(), key=lambda par: par[0] not in inscritos), *(('', n) for n in sem_registro)]:
        if uid in vieram or nick.lower() in usados:
            continue
        usados.add(nick.lower())
        total, ultima = contagem.get(nick.lower(), (0, None))
        detalhes = [f'já tem {total}/{LIMITE}, a última em {ultima:%d/%m}'] if total else []
        if uid in outra:
            detalhes.append(f'estava na call {outra[uid]}')
        if not uid:
            detalhes.append('sem registro: pode ter ido, e a DM não sai')
        faltas.append(Falta(nick, uid, uid in inscritos, total, ' · '.join(detalhes)))
    return sorted(faltas, key=lambda f: (not f.inscrito, f.nick.lower()))


def resumo(event, chamada, faltas):
    """O resultado da chamada, igual para quem a fez e para a liderança."""
    vieram, inscritos = set(chamada['presentes']), set(chamada['inscritos'])

    def nomes(ids):
        ids = sorted(ids, key=lambda i: i not in chamada['outra_call'])
        texto = ', '.join(f'<@{i}>' + (f' (na call {chamada["outra_call"][i]})' if i in chamada['outra_call'] else '')
                          for i in ids[:NOMES_NO_RESUMO])
        return texto + (f' e mais {len(ids) - NOMES_NO_RESUMO}' if len(ids) > NOMES_NO_RESUMO else '')

    linhas = [hora_do_evento(event),
              f'Chamada de <@{chamada["feita_por"]}> às {chamada["feita_em"]:%H:%M}, na call **{chamada["nome_call"]}**.', '',
              f'✅ **Vieram {len(inscritos & vieram)} dos {len(inscritos)} inscritos.**']
    if inscritos - vieram:
        linhas.append(f'🔴 **Se inscreveram e não estavam na call ({len(inscritos - vieram)}):** ' + nomes(inscritos - vieram))
    if vieram - inscritos:
        linhas.append(f'🎧 **Na call sem vaga no evento ({len(vieram - inscritos)}):** '
                      + nomes(vieram - inscritos))
    sem_registro = sum(not f.dono for f in faltas)
    linhas.append(f'👀 **{sum(bool(f.dono) and not f.inscrito for f in faltas)}** da guild nem se inscreveram nem vieram'
                  + (f', e mais **{sem_registro}** sem registro que o bot não sabe se vieram.' if sem_registro else '.'))
    if not eh_cta(event['title']):
        linhas += ['', '⚠️ O título não diz CTA. Confira se este evento era obrigatório antes de dar advertência.']
    return discord.Embed(title=cortar('📋 Chamada: ' + (event['title'] or 'Evento'), LIM_TITULO),
                         description=cortar('\n'.join(linhas), LIM_DESCRICAO), color=cores.OURO)


# ── Telas ────────────────────────────────────────────────────────────────────
class FazerChamadaView(LoggedView):
    """O botão no tópico. O evento é achado pelo tópico, então ele vale depois de um reinício."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label='📋 Fazer chamada', style=discord.ButtonStyle.primary, custom_id='xnm:chamada_fazer')
    async def fazer(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.client.get_cog('ChamadaCog').fazer(interaction)


class ConferirView(LoggedView):
    """O botão na mensagem da liderança. A chamada é achada pela mensagem."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label='⚠️ Conferir faltas', style=discord.ButtonStyle.primary, custom_id='xnm:chamada_conferir')
    async def conferir(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.client.get_cog('ChamadaCog').conferir(interaction)


class FaltasView(LoggedView):
    """Quem leva advertência. Só quem abriu vê, e nada sai antes da tela seguinte."""

    def __init__(self, cog, event, mensagem, faltas, marcados, pagina=0):
        super().__init__(timeout=900)
        self.cog, self.event, self.mensagem, self.faltas = cog, event, mensagem, faltas
        self.marcados, self.pagina = set(marcados), pagina
        listas = []
        for inscrito in (True, False):
            grupo = [i for i, f in enumerate(faltas) if f.inscrito is inscrito]
            listas += [grupo[i:i + POR_LISTA] for i in range(0, len(grupo), POR_LISTA)]
        self.paginas = [listas[i:i + LISTAS_POR_PAGINA] for i in range(0, len(listas), LISTAS_POR_PAGINA)]
        for lista in self.paginas[pagina]:
            self._por_lista(lista)
        self._por_botoes()

    def _por_lista(self, lista):
        primeira, ultima = self.faltas[lista[0]], self.faltas[lista[-1]]
        titulo = 'Se inscreveram e não foram' if primeira.inscrito else 'Nem se inscreveram'
        sel = discord.ui.Select(
            placeholder=cortar(f'{titulo}: {primeira.nick} a {ultima.nick}', 100), min_values=0, max_values=len(lista),
            options=[discord.SelectOption(label=cortar(self.faltas[i].nick, 100), value=str(i), default=i in self.marcados,
                                          description=cortar(self.faltas[i].detalhe, 100) or None) for i in lista])
        sel.callback = functools.partial(self._marcou, sel, lista)
        self.add_item(sel)

    def _por_botoes(self):
        botoes = [('Continuar', discord.ButtonStyle.primary, self._continuar),
                  ('Ninguém leva advertência', discord.ButtonStyle.secondary, self._ninguem)]
        if len(self.paginas) > 1:
            botoes.insert(0, (f'Mais nomes ({self.pagina + 1} de {len(self.paginas)}) ▶',
                              discord.ButtonStyle.secondary, self._mais_nomes))
        for rotulo, estilo, ao_clicar in botoes:
            b = discord.ui.Button(label=rotulo, style=estilo)
            b.callback = ao_clicar
            self.add_item(b)

    def embed(self):
        return discord.Embed(
            title=cortar('⚠️ Quem leva advertência: ' + (self.event['title'] or 'Evento'), LIM_TITULO), color=cores.OURO,
            description='Marque só quem estava **online no jogo** e não foi.\n\n'
                        '• Já vêm marcados os que se inscreveram e não foram: desmarque quem avisou.\n'
                        '• Os outros estão em ordem alfabética: nem se inscreveram nem foram.\n\n'
                        'Nada sai agora. Em **Continuar** você vê a lista final antes de confirmar.')

    async def _marcou(self, sel, lista, interaction):
        self.marcados = (self.marcados - set(lista)) | {int(v) for v in sel.values}
        await interaction.response.defer()

    async def _mais_nomes(self, interaction):
        await self.reabrir(interaction, (self.pagina + 1) % len(self.paginas))

    async def reabrir(self, interaction, pagina=None):
        tela = FaltasView(self.cog, self.event, self.mensagem, self.faltas, self.marcados,
                          self.pagina if pagina is None else pagina)
        await interaction.response.edit_message(embed=tela.embed(), view=tela)

    async def _continuar(self, interaction):
        await self._ir_para_o_fim(interaction, [self.faltas[i] for i in sorted(self.marcados)])

    async def _ninguem(self, interaction):
        await self._ir_para_o_fim(interaction, [])

    async def _ir_para_o_fim(self, interaction, escolhidos):
        tela = ConfirmarView(self, escolhidos)
        await interaction.response.edit_message(embed=tela.embed(), view=tela)


class ConfirmarView(LoggedView):
    """A última tela: o motivo e com quantas faltas cada um fica."""

    def __init__(self, lista, escolhidos):
        super().__init__(timeout=900)
        self.lista, self.escolhidos, self.enviado = lista, escolhidos, False
        for rotulo, estilo, ao_clicar in (
                (f'Confirmar {_advertencias(len(escolhidos))}' if escolhidos else 'Fechar sem advertência',
                 discord.ButtonStyle.danger if escolhidos else discord.ButtonStyle.primary, self._confirmar),
                ('Voltar', discord.ButtonStyle.secondary, lista.reabrir)):
            b = discord.ui.Button(label=rotulo, style=estilo)
            b.callback = ao_clicar
            self.add_item(b)

    def embed(self):
        if not self.escolhidos:
            return discord.Embed(title='Fechar a chamada?', color=cores.OURO,
                                 description='Ninguém vai levar advertência por este evento.')
        linhas = [f'Motivo na DM: *{motivo_da_falta(self.lista.event)}*', '']
        for f in self.escolhidos:
            n = f.total + 1
            linhas.append(f'• **{discord.utils.escape_markdown(f.nick)}**: {n}/{LIMITE}'
                          + (' ⛔ expulsão em 24 horas: confira antes' if n >= LIMITE else '')
                          + ('' if f.dono else ' · sem registro, a DM não sai'))
        return discord.Embed(title=f'Confirmar {_advertencias(len(self.escolhidos))}?', color=cores.VERMELHO,
                             description=caber(linhas, LIM_DESCRICAO, lambda fora: f'_… e mais {len(fora)} pessoa(s)._'))

    async def _confirmar(self, interaction):
        await interaction.response.defer(ephemeral=True)
        if self.enviado:
            return              # clique duplo
        self.enviado = True
        event, quem = self.lista.event, interaction.user.display_name
        try:
            fechada = await database.run_db(_fechar, event['id'], quem, {f.nick: f.dono for f in self.escolhidos},
                                            motivo_da_falta(event))
        except Exception as e:
            self.enviado = False
            print(f'[chamada] fechar o evento {event["id"]}: {e!r}', file=sys.stderr)
            await interaction.followup.send('❌ Não consegui gravar agora (falha no banco). Nada foi enviado. '
                                            'Clique em confirmar de novo em instantes.', ephemeral=True)
            return
        if fechada is None:
            await interaction.edit_original_response(content=JA_CONFERIDA, embed=None, view=None)
            return
        chamada, n = fechada
        texto = (f'✅ Confirmado: {_advertencias(n)}. As DMs saem em até um minuto, e o resumo aparece no canal de logs.'
                 if n else '✅ Chamada fechada sem advertência.')
        chegaram = [f'**{f.nick}**' for f in self.escolhidos if f.dono in chamada['presentes']]
        if chegaram:
            texto += f'\nFicou de fora quem apareceu na call depois que você abriu a lista: {", ".join(chegaram)}.'
        await interaction.edit_original_response(content=cortar(texto, 2000), embed=None, view=None)
        final = resumo(event, chamada, [f for f in self.lista.faltas if f.dono not in chamada['presentes']])
        final.color = cores.VERDE
        final.set_footer(text=f'Conferida por {quem} às {chamada["conferida_em"]:%H:%M}: {_advertencias(n)}.')
        with sem_derrubar('chamada: fechar a mensagem da liderança', discord.NotFound):
            await self.lista.mensagem.edit(embed=final, view=None)


class ChamadaCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._uma_por_vez = asyncio.Lock()      # dois cliques juntos mandariam duas mensagens à liderança
        self._tabelas_ok = False

    async def _garantir_tabelas(self):
        if self._tabelas_ok:
            return
        try:
            await database.run_db(_criar_tabelas)
            self._tabelas_ok = True
        except Exception as e:
            print(f'[chamada] tabela não criada: {e!r}', file=sys.stderr)

    async def cog_load(self):
        await self._garantir_tabelas()
        self.bot.add_view(FazerChamadaView())
        self.bot.add_view(ConferirView())

    async def pedir(self, event):
        """Na hora de um CTA, põe o botão no tópico. Chamado de minuto em minuto pelo aviso de eventos."""
        if not eh_cta(event['title']) or not event.get('thread_id'):
            return
        await self._garantir_tabelas()
        try:
            if not await database.run_db(_marcar_pedida, event['id']):
                return
        except Exception as e:
            print(f'[chamada] pedir no evento {event["id"]}: {e!r}', file=sys.stderr)
            return
        guild = config.get_home_guild(self.bot)
        try:
            tid = int(event['thread_id'])
            topico = (guild and guild.get_thread(tid)) or await self.bot.fetch_channel(tid)
            quem = discord.utils.get(guild.members, name=event.get('created_by')) if guild else None
            await topico.send((f'📋 **Hora da chamada.** {quem.mention if quem else "Puxador"}, entre na call do CTA e clique no '
                               'botão quando o mass fechar. Chegou mais gente depois? Clique de novo, que eu somo.'),
                              view=FazerChamadaView(),
                              allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[quem] if quem else False))
        except Exception as e:
            print(f'[chamada] botão no evento {event["id"]}, tento no próximo minuto: {e!r}', file=sys.stderr)
            with sem_derrubar('chamada: soltar a marca do botão'):
                await database.run_db(_desmarcar_pedida, event['id'])

    @app_commands.command(name='chamada', description='Faz a chamada do evento deste tópico: quem está na sua call.')
    async def chamada(self, interaction: discord.Interaction):
        await self.fazer(interaction)

    def _por_que_nao(self, event, quem):
        if not event:
            return '❌ Este tópico não é de nenhum evento. Use no tópico criado junto com o evento.'
        if not pode_organizar(event, quem):
            return SO_PUXADOR
        if event['status'] == 'cancelled':
            return '❌ Este evento foi cancelado. Se ele aconteceu, use `/advertencia` para quem faltou.'
        falta = inicio_do_evento(event) - datetime.now(BRT)
        if falta > ABRE_ANTES:
            return f'❌ Ainda é cedo: use a chamada a partir de 30 minutos antes do evento ({hora_do_evento(event)}).'
        if falta < -FECHA_DEPOIS:
            return '❌ Este evento já passou há muito tempo. Use `/advertencia` para quem faltou.'
        if not quem.voice or not quem.voice.channel:
            return '❌ Entre na call do CTA e clique de novo: eu anoto quem está nela com você.'
        return ''

    async def _lideranca(self, guild, chamada, embed):
        """Manda o resultado ao canal de logs, ou atualiza o que já está lá. True se deu certo."""
        try:
            canal_id = await database.run_db(database.get_config, 'channel_logs')
            canal = guild.get_channel(int(canal_id)) if canal_id else None
            if canal is None:
                return False
            if chamada['mensagem_id']:
                try:
                    await canal.get_partial_message(int(chamada['mensagem_id'])).edit(embed=embed)
                    return True
                except discord.NotFound:
                    pass            # apagaram: manda outra
            mensagem = await canal.send(embed=embed, view=ConferirView(), allowed_mentions=SEM_MENCOES)
            await database.run_db(_guardar_mensagem, chamada['event_id'], str(mensagem.id))
            return True
        except Exception as e:
            print(f'[chamada] mandar o evento {chamada["event_id"]} para a liderança: {e!r}', file=sys.stderr)
            return False

    async def _faltas(self, guild, chamada):
        vinculos = await database.run_db(database.personagens_vinculados)
        guardado = json.loads(await database.run_db(database.get_config, FALTA_LIGAR) or '{}')
        sem_registro = [q[len('jogo:'):] for q in guardado.get('quem', ()) if q.startswith('jogo:')]
        contagem = {p.lower(): (n, d) for p, n, d in await database.run_db(advertencias._listar)}
        return quem_faltou(chamada, guild.members, vinculos, sem_registro, contagem)

    async def fazer(self, interaction):
        """Anota quem está na call de quem clicou e manda o resultado para a liderança."""
        await interaction.response.defer(ephemeral=True)
        await self._garantir_tabelas()
        quem, guild = interaction.user, interaction.guild
        try:
            event = await database.run_db(database.get_scheduled_event_by_thread_any_status, str(interaction.channel_id))
            recusa = self._por_que_nao(event, quem)
            if recusa:
                await interaction.followup.send(recusa, ephemeral=True)
                return
            call = quem.voice.channel
            inscritos = {str(a['discord_id']) for a in await database.run_db(database.get_slot_assignments, event['id'])}
            outra = {str(m.id): cortar(canal.name, 40) for canal in (*guild.voice_channels, *guild.stage_channels)
                     if canal.id != call.id for m in canal.members if not m.bot}
            async with self._uma_por_vez:
                chamada = await database.run_db(_somar, event['id'], {str(m.id) for m in call.members if not m.bot}, outra,
                                                inscritos, str(quem.id), cortar(call.name, 40))
                if chamada is None:
                    await interaction.followup.send(JA_CONFERIDA, ephemeral=True)
                    return
                embed = resumo(event, chamada, await self._faltas(guild, chamada))
                foi = await self._lideranca(guild, chamada, embed)
        except Exception as e:
            print(f'[chamada] fazer no tópico {interaction.channel_id}: {e!r}', file=sys.stderr)
            await interaction.followup.send(BANCO_FORA, ephemeral=True)
            return
        await interaction.followup.send(
            '✅ **Chamada feita.** A liderança já pode conferir as faltas. Chegou mais gente? Faça a chamada de novo, que eu somo.'
            if foi else '⚠️ A chamada ficou guardada, mas não consegui mandar para a liderança. '
                        'Confira o canal de logs em `/configurar_canal` e faça a chamada de novo.',
            embed=embed, ephemeral=True, allowed_mentions=SEM_MENCOES)

    async def conferir(self, interaction):
        """Abre, só para o Líder ou Vice que clicou, a lista de quem faltou."""
        await interaction.response.defer(ephemeral=True)
        if not is_financial(interaction.user):
            await interaction.followup.send(SO_LIDERANCA, ephemeral=True)
            return
        try:
            chamada = await database.run_db(_da_mensagem, str(interaction.message.id))
            event = await database.run_db(database.get_scheduled_event, chamada['event_id']) if chamada else None
            faltas = await self._faltas(interaction.guild, chamada) if event else []
        except Exception as e:
            print(f'[chamada] conferir a mensagem {interaction.message.id}: {e!r}', file=sys.stderr)
            await interaction.followup.send(BANCO_FORA, ephemeral=True)
            return
        if event is None:
            await interaction.followup.send('❌ Este evento foi apagado no site. Se alguém faltou, use `/advertencia`.', ephemeral=True)
            return
        if chamada['conferida_em']:
            await interaction.followup.send(JA_CONFERIDA, ephemeral=True)
            return
        if not faltas:
            await interaction.followup.send('✅ Ninguém faltou: não há advertência para dar.', ephemeral=True)
            return
        tela = FaltasView(self, event, interaction.message, faltas, {i for i, f in enumerate(faltas) if f.inscrito})
        await interaction.followup.send(embed=tela.embed(), view=tela, ephemeral=True)


async def setup(bot):
    await bot.add_cog(ChamadaCog(bot))
