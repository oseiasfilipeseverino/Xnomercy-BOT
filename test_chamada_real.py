"""Chamada do CTA: do botão no tópico até a DM de quem faltou (C-01, 28/12/2026).

De verdade: o banco, as telas e a fila de advertências. De mentira: o Discord.
Uso:  python testes_banco.py test_chamada_real.py
"""
import asyncio
import contextlib
import io
import itertools
import json
import os
import pathlib
import sys
import types
from datetime import datetime, timedelta

if not os.environ.get('XNM_BANCO_DESCARTAVEL'):
    print('  (fora da testes_banco.py: pulado)')
    sys.exit(0)

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import discord
import config
import database
import permissions
import advertencias as AD
import auto_purge
import chamada as CH
import scheduled_events as SE

AD.PAUSA_DM = 0
database.init_db()
AD._criar_tabelas()
CH._criar_tabelas()
conn = database.get_connection()
conn.autocommit = True
k = conn.cursor()


def sql(q, a=()):
    k.execute(q, a)
    return list(k.fetchall()) if k.description else None


for t in ('chamadas', 'advertencias', 'advertencia_fila', 'slot_assignments', 'scheduled_events'):
    sql(f'DELETE FROM {t}')
sql("DELETE FROM guild_config WHERE key LIKE 'personagem:%' OR key IN ('channel_logs', 'falta_ligar')")
permissions._cache.clear()
for p, cargos in (('financial', ['Líder', 'Vice Líder']), ('events', ['Líder', 'Puxador de Conteúdo']),
                  ('members', ['Líder', 'Vice Líder', 'Puxador de Conteúdo', 'Membro'])):
    permissions._cache[p] = (cargos, 9e12)


# ── Discord de mentira ───────────────────────────────────────────────────────
def erro(status):
    classe = {403: discord.Forbidden, 404: discord.NotFound}.get(status, discord.HTTPException)
    return classe(types.SimpleNamespace(status=status, reason='x'), 'x')


class Pessoa:
    def __init__(self, uid, apelido, *cargos, bot=False):
        self.id, self.nick, self.display_name, self.name = uid, apelido, apelido, f'conta{uid}'
        self.roles, self.bot, self.voice = [types.SimpleNamespace(name=c) for c in cargos], bot, None
        self.mention, self.dms = f'<@{uid}>', []

    async def send(self, texto, **kw):
        self.dms.append(texto)


PROXIMA = itertools.count(1000)


class Mensagem:
    def __init__(self, canal, mid, **kw):
        self.canal, self.id, self.kw = canal, mid, kw

    async def edit(self, **kw):
        await asyncio.sleep(self.canal.demora)
        if self.id not in self.canal.mensagens:
            raise erro(404)
        self.canal.edicoes += 1
        self.kw.update(kw)


class Canal:
    demora = 0

    def __init__(self, cid):
        self.id, self.mensagens, self.edicoes, self.quebra = cid, {}, 0, []

    async def send(self, texto=None, **kw):
        await asyncio.sleep(self.demora)
        if self.quebra:
            raise self.quebra.pop(0)
        mid = next(PROXIMA)              # número de mensagem nunca se repete
        self.mensagens[mid] = Mensagem(self, mid, content=texto, **kw)
        return self.mensagens[mid]

    def get_partial_message(self, mid):
        return self.mensagens.get(mid) or Mensagem(self, mid)

    @property
    def ultima(self):
        return list(self.mensagens.values())[-1]


class Topico(discord.Thread, Canal):
    __slots__ = ('id', 'mensagens', 'edicoes', 'quebra')

    def __init__(self, cid):
        Canal.__init__(self, cid)

    send = Canal.send


PUXADOR = Pessoa(10, '[NM] Ana', 'Puxador de Conteúdo', 'Membro')
VICE = Pessoa(11, '[Vice. Lider] Bia', 'Vice Líder', 'Membro')
CAIO, DAVI, EVA = (Pessoa(20 + i, f'[NM] {n}', 'Membro') for i, n in enumerate(('Caio', 'Davi', 'Eva')))
FABI = Pessoa(23, '[NM] Fabi 🏹', 'Membro')          # sem registro, e está na lista de quem falta ligar
GIL = Pessoa(30, '[NM] Gil', 'Membro')              # nem se inscreveu, e está em outra call
LOBO = Pessoa(31, '[NM] Lobo Mau 🐺', 'Membro')      # sem registro, e com apelido de duas palavras
AMIGO = Pessoa(40, '[AMG] Hugo', 'Amigo')
ROBO = Pessoa(99, 'KOBRA', 'Membro', bot=True)
LOGS, TOPICO = Canal(77), Topico(50)
CALL = types.SimpleNamespace(id=1, name='CTA', members=[])
DG = types.SimpleNamespace(id=2, name='DG 2', members=[])
GUILD = types.SimpleNamespace(
    id=9, members=[PUXADOR, VICE, CAIO, DAVI, EVA, FABI, GIL, LOBO, AMIGO, ROBO], voice_channels=[CALL, DG],
    stage_channels=[], get_channel=lambda i: LOGS if i == 77 else None,
    get_thread=lambda i: TOPICO if i == 50 else None,
    get_member=lambda i: discord.utils.get(GUILD.members, id=i))
config.get_home_guild = lambda bot: GUILD


def na_call(*gente, outra=()):
    for m in GUILD.members:
        m.voice = None
    CALL.members, DG.members = list(gente), list(outra)
    for canal in (CALL, DG):
        for m in canal.members:
            m.voice = types.SimpleNamespace(channel=canal)


class Bot:
    def __init__(self):
        self.cogs, self.views = {}, []

    def get_cog(self, nome):
        return self.cogs.get(nome)

    def add_view(self, view):
        self.views.append(view)

    async def fetch_channel(self, i):
        raise erro(404)


class Clique:
    """Uma interação: o que a pessoa vê fica em `respostas` (texto, embed, view)."""
    def __init__(self, quem, canal=TOPICO, mensagem=None):
        self.user, self.channel, self.channel_id, self.guild = quem, canal, canal.id, GUILD
        self.client, self.message, self.respostas = BOT, mensagem, []
        self.response = types.SimpleNamespace(defer=self._defer, is_done=lambda: True,
                                              edit_message=self._mostra, send_message=self._mostra)
        self.followup = types.SimpleNamespace(send=self._mostra)
        self.edit_original_response = self._mostra

    async def _defer(self, **kw):
        pass

    async def _mostra(self, content=None, **kw):
        self.respostas.append((content, kw.get('embed'), kw.get('view')))
        if content and content[0] in '❌⚠':
            checar(kw.get('ephemeral', True), 'recusa só para quem clicou')

    @property
    def texto(self):
        return '\n'.join(f'{c or ""} {(e.title or "") + " " + (e.description or "") if e else ""}' for c, e, _ in self.respostas)

    @property
    def tela(self):
        return self.respostas[-1][2]


BOT = Bot()


def evento(quando=timedelta(minutes=-2), titulo='CTA ZvZ', inscritos=(CAIO, DAVI, EVA, AMIGO), status='waiting'):
    sql('DELETE FROM chamadas')
    sql('DELETE FROM slot_assignments')
    sql('DELETE FROM scheduled_events')
    hora = (datetime.now(SE.BRT) + quando).replace(second=0, microsecond=0)
    [[eid]] = sql('''INSERT INTO scheduled_events (title, description, channel_id, thread_id, message_id, slots,
                     scheduled_time, status, created_by) VALUES (%s, '', '60', '50', '50', %s, %s, %s, 'conta10') RETURNING id''',
                  (titulo, json.dumps([{'name': f'Vaga {i}'} for i in range(1, 26)]), hora.isoformat(), status))
    for i, m in enumerate(inscritos, 1):
        sql('INSERT INTO slot_assignments (scheduled_event_id, slot_number, discord_id, username, assigned_at) '
            "VALUES (%s, %s, %s, %s, '2026-12-28T00:00:00')", (eid, i, str(m.id), m.display_name))
    LOGS.mensagens.clear(), TOPICO.mensagens.clear()
    LOGS.edicoes = 0
    sql('DELETE FROM advertencia_fila')
    return eid, hora


async def clicar(quem, canal=TOPICO, mensagem=None):
    it = Clique(quem, canal, mensagem)
    await (cog.fazer(it) if mensagem is None else mensagem.kw['view'].conferir.callback(it))
    return it


def selects(tela):
    return [i for i in tela.children if isinstance(i, discord.ui.Select)]


def opcoes(tela):
    return {o.label: o for s in selects(tela) for o in s.options}


def botao(tela, comeco):
    return next(b for b in tela.children if isinstance(b, discord.ui.Button) and b.label.startswith(comeco))


async def marcar(tela, *nomes):
    """Deixa marcados só estes nomes, em cada lista da página, como a pessoa faria na tela."""
    for s in selects(tela):
        s._values = [o.value for o in s.options if o.label in nomes]
        await s.callback(Clique(VICE, LOGS))


async def tudo():
    global cog
    sql("INSERT INTO guild_config (key, value) VALUES ('channel_logs', '77')")
    for m, nome in ((PUXADOR, 'Ana'), (VICE, 'Bia'), (CAIO, 'Caio'), (DAVI, 'Davi'), (EVA, 'Eva'), (GIL, 'Gil')):
        sql('INSERT INTO guild_config (key, value) VALUES (%s, %s)', (f'personagem:{m.id}', nome))
    sql('INSERT INTO guild_config (key, value) VALUES (%s, %s)', (auto_purge.FALTA_LIGAR, json.dumps(
        {'dia': '2026-12-28', 'quem': ['jogo:semregistro', 'jogo:fabi', 'membro:40', 'apelido:1:x']})))

    cog = CH.ChamadaCog(BOT)
    adv = AD.AdvertenciasCog(BOT)
    BOT.cogs.update(ChamadaCog=cog, AdvertenciasCog=adv)
    await cog.cog_load()
    checar({i.custom_id for v in BOT.views for i in v.children} == {'xnm:chamada_fazer', 'xnm:chamada_conferir'}
           and all(v.is_persistent() for v in BOT.views), 'os dois botões continuam valendo depois de um reinício')

    print('\n-- na hora do CTA, o botão entra no tópico')
    ev = SE.ScheduledEventsCog.__new__(SE.ScheduledEventsCog)
    ev.bot, ev._datas_ilegiveis = BOT, set()

    async def nada(*a, **kw):
        pass
    ev._notify_dm = nada
    for titulo, quando, esperado in (('CTA ZvZ', -2, 1), ('Full push 25', -2, 0), ('CTA ZvZ', 20, 0), ('CTA ZvZ', -40, 0),
                                     ('Treino pro cta de hoje', -2, 1), ('ACTAS', -2, 0)):
        evento(timedelta(minutes=quando), titulo)
        await SE.ScheduledEventsCog.notification_task.coro(ev)
        await SE.ScheduledEventsCog.notification_task.coro(ev)      # o minuto seguinte
        checar(len(TOPICO.mensagens) == esperado, f'"{titulo}", {quando:+} min: {len(TOPICO.mensagens)} mensagem(ns), esperado {esperado}')
    evento()
    TOPICO.quebra = [erro(500)]
    with contextlib.redirect_stderr(io.StringIO()):
        await SE.ScheduledEventsCog.notification_task.coro(ev)
    checar(not TOPICO.mensagens, 'preparo: o Discord falhou nesta volta')
    await SE.ScheduledEventsCog.notification_task.coro(ev)
    checar(len(TOPICO.mensagens) == 1, 'e no minuto seguinte o botão entra')
    msg = TOPICO.ultima.kw
    checar('<@10>' in msg['content'] and [u.id for u in msg['allowed_mentions'].users] == [10] and not msg['allowed_mentions'].everyone,
           'chama só quem criou o evento')

    print('\n-- quem não pode, e quando não dá')
    eid, _ = evento()
    na_call(PUXADOR, CAIO)
    checar('Puxador' in (await clicar(CAIO)).texto, 'membro comum não faz chamada')
    na_call(CAIO)
    checar('call' in (await clicar(PUXADOR)).texto, 'fora da call: pede para entrar')
    na_call(PUXADOR)
    evento(timedelta(hours=3))
    checar('30 minutos antes' in (await clicar(PUXADOR)).texto, 'três horas antes: ainda é cedo')
    evento(timedelta(hours=-13))
    checar('/advertencia' in (await clicar(PUXADOR)).texto, 'no dia seguinte: tarde demais')
    evento(status='cancelled')
    checar('cancelado' in (await clicar(PUXADOR)).texto, 'evento cancelado')
    sql('DELETE FROM scheduled_events')
    checar('não é de nenhum evento' in (await clicar(PUXADOR)).texto, 'tópico que não é de evento')
    checar(not LOGS.mensagens and not sql('SELECT 1 FROM chamadas'), 'e nada disso vira chamada')

    print('\n-- a chamada')
    eid, hora = evento()
    na_call(PUXADOR, VICE, CAIO, ROBO, outra=[GIL, DAVI])
    it = await clicar(PUXADOR)
    checar(len(LOGS.mensagens) == 1, 'a liderança recebe uma mensagem')
    texto = LOGS.ultima.kw['embed'].description
    checar('**Vieram 1 dos 4 inscritos.**' in texto, 'conta quem veio')
    faltaram = next(l for l in texto.split('\n') if l.startswith('🔴'))
    checar('(3)' in faltaram and '<@21> (na call DG 2)' in faltaram and '<@22>' in faltaram and '<@40>' in faltaram,
           f'diz quem se inscreveu e não veio, e quem está em outra call ({faltaram})')
    sem_vaga = next(l for l in texto.split('\n') if l.startswith('🎧'))
    checar('<@10>' in sem_vaga and '<@11>' in sem_vaga and '<@99>' not in sem_vaga, f'e quem foi sem vaga, menos os bots ({sem_vaga})')
    checar('**3** da guild' in texto and '**1** sem registro' in texto, f'e quantos nem se inscreveram ({texto[-160:]})')
    checar('Conferir faltas' in LOGS.ultima.kw['view'].children[0].label, 'com o botão para conferir')
    checar('🔴' in it.respostas[-1][1].description and 'liderança' in it.texto, 'quem fez a chamada vê o mesmo resultado')
    checar(not sql('SELECT 1 FROM advertencias') and not sql('SELECT 1 FROM advertencia_fila'), 'e ninguém levou advertência')

    print('\n-- chegou gente depois')
    na_call(PUXADOR, DAVI)
    await clicar(PUXADOR)
    texto = LOGS.ultima.kw['embed'].description
    checar(len(LOGS.mensagens) == 1 and LOGS.edicoes == 1, 'a mesma mensagem muda, sem mandar outra')
    checar('**Vieram 2 dos 4 inscritos.**' in texto, 'soma: vale quem apareceu em qualquer um dos cliques')
    LOGS.mensagens.clear()
    LOGS.demora = 0.15                  # como o Discord de verdade: os dois cliques se cruzam
    await asyncio.gather(clicar(PUXADOR), clicar(PUXADOR))
    LOGS.demora = 0
    checar(len(LOGS.mensagens) == 1, 'apagaram a mensagem: manda outra; e o clique duplo não manda duas')

    print('\n-- conferir as faltas')
    checar('Líder' in (await clicar(PUXADOR, LOGS, LOGS.ultima)).texto, 'quem fez a chamada não confere: só Líder ou Vice')
    AD._registrar('Eva', '22', 'x', 'teste'), AD._registrar('Eva', '22', 'x', 'teste')
    it = await clicar(VICE, LOGS, LOGS.ultima)
    tela = it.tela
    nomes = opcoes(tela)
    checar(set(nomes) == {'Eva', 'fabi', 'Gil', 'Lobo Mau 🐺', 'semregistro'}, f'só quem faltou e é da guild, cada um uma vez ({sorted(nomes)})')
    checar(nomes['fabi'].description is None, 'quem está no servidor não aparece como "sem registro"')
    checar([n for n, o in nomes.items() if o.default] == ['Eva'], 'já vem marcado só quem se inscreveu e não foi')
    checar('2/3' in nomes['Eva'].description and 'DG 2' in nomes['Gil'].description and 'registro' in nomes['semregistro'].description,
           'e cada nome diz o que se sabe: faltas que já tem, outra call, sem registro')
    checar('online' in it.texto, 'a tela lembra que a regra é para quem estava online')

    await marcar(tela, 'Eva', 'Gil', 'Lobo Mau 🐺', 'semregistro')
    it = Clique(VICE, LOGS)
    await botao(tela, 'Continuar').callback(it)
    motivo = f'Não foi ao CTA de {hora:%d/%m} ({hora:%H:%M})'
    checar(motivo in it.texto and '**Eva**: 3/3' in it.texto and '24 horas' in it.texto and '**Gil**: 1/3' in it.texto,
           f'antes de sair, mostra o motivo e com quantas cada um fica ({it.texto})')
    checar(not sql('SELECT 1 FROM advertencia_fila'), 'e nada saiu ainda')
    confirma = it.tela
    volta = Clique(VICE, LOGS)
    await botao(confirma, 'Voltar').callback(volta)
    checar({n for n, o in opcoes(volta.tela).items() if o.default} == {'Eva', 'Gil', 'Lobo Mau 🐺', 'semregistro'}, 'Voltar mantém o que foi marcado')
    outra_tela = (await clicar(VICE, LOGS, LOGS.ultima)).tela       # outra pessoa conferindo ao mesmo tempo
    it2 = Clique(VICE, LOGS)
    await botao(outra_tela, 'Continuar').callback(it2)

    it = Clique(VICE, LOGS)
    real = database.run_db

    async def caiu(fn, *a, **kw):
        raise OSError('banco fora')
    database.run_db = caiu
    with contextlib.redirect_stderr(io.StringIO()):
        await botao(confirma, 'Confirmar').callback(it)
    database.run_db = real
    checar('❌' in it.texto and not sql('SELECT 1 FROM advertencia_fila'), 'banco fora na hora de confirmar: avisa, e nada saiu')
    it = Clique(VICE, LOGS)
    await botao(confirma, 'Confirmar').callback(it)
    duplo = Clique(VICE, LOGS)
    await botao(confirma, 'Confirmar').callback(duplo)
    checar(not duplo.respostas, 'o clique duplo não troca o "Confirmado" por outra mensagem')
    checar(len(sql('SELECT 1 FROM advertencia_fila')) == 1 and '4 advertências' in it.texto, f'confirmado: um pedido só na fila ({it.texto})')
    checar(LOGS.ultima.kw['view'] is None and 'Bia' in LOGS.ultima.kw['embed'].footer.text and '4 advertências' in LOGS.ultima.kw['embed'].footer.text,
           'a mensagem da liderança fecha, com quem conferiu')
    it = Clique(VICE, LOGS)
    await botao(it2.tela, 'Confirmar').callback(it)
    checar('já conferiu' in it.texto and len(sql('SELECT 1 FROM advertencia_fila')) == 1, 'a outra tela aberta não manda de novo')
    na_call(PUXADOR)
    checar('já conferiu' in (await clicar(PUXADOR)).texto, 'e a chamada não abre outra vez')

    print('\n-- as advertências saem pela fila de sempre')
    await AD.AdvertenciasCog.checar_fila.coro(adv)
    checar(len(EVA.dms) == 1 and '3ª ADVERTÊNCIA' in EVA.dms[0] and motivo in EVA.dms[0], 'a DM chega, com o motivo e a contagem')
    checar(len(GIL.dms) == 1 and len(LOBO.dms) == 1, 'inclusive a de quem não tem registro mas está no servidor')
    checar(sorted(map(tuple, sql('SELECT LOWER(player), discord_id FROM advertencias WHERE motivo=%s', (motivo,))))
           == [('eva', '22'), ('gil', '30'), ('lobo mau 🐺', '31'), ('semregistro', '')], 'e cada falta fica no nome certo')
    checar(not any(m.dms for m in (PUXADOR, VICE, CAIO, DAVI, FABI, AMIGO)), 'quem foi, e quem não foi marcado, não recebe nada')
    await AD.AdvertenciasCog.checar_fila.coro(adv)
    checar(len(EVA.dms) == 1, 'e não sai de novo na volta seguinte')

    print('\n-- chegou enquanto a liderança conferia')
    evento()
    na_call(PUXADOR)
    await clicar(PUXADOR)
    tela = (await clicar(VICE, LOGS, LOGS.ultima)).tela
    await marcar(tela, 'Caio', 'Eva')
    fim = Clique(VICE, LOGS)
    await botao(tela, 'Continuar').callback(fim)
    na_call(PUXADOR, CAIO)
    await clicar(PUXADOR)
    it = Clique(VICE, LOGS)
    await botao(fim.tela, 'Confirmar').callback(it)
    pedido = sql('SELECT nicks FROM advertencia_fila')
    checar(pedido == [['Eva']] and '1 advertência.' in it.texto and '**Caio**' in it.texto,
           f'quem chegou não leva advertência pela tela aberta antes, e a pessoa é avisada disso ({pedido}, {it.texto})')
    checar('1 advertência.' in LOGS.ultima.kw['embed'].footer.text, 'e a mensagem da liderança conta certo')

    print('\n-- ninguém merece advertência')
    evento()
    na_call(PUXADOR, CAIO)
    await clicar(PUXADOR)
    tela = (await clicar(VICE, LOGS, LOGS.ultima)).tela
    it = Clique(VICE, LOGS)
    await botao(tela, 'Ninguém').callback(it)
    checar('Ninguém vai levar' in it.texto, 'mostra que não sai nada')
    fecha = Clique(VICE, LOGS)
    await botao(it.tela, 'Fechar').callback(fecha)
    checar(not sql('SELECT 1 FROM advertencia_fila') and 'sem advertência' in LOGS.ultima.kw['embed'].footer.text, 'fecha sem advertência')

    print('\n-- todo mundo da guild foi')
    evento(inscritos=(CAIO,))
    na_call(PUXADOR, VICE, CAIO, DAVI, EVA, FABI, GIL, LOBO)
    sql('UPDATE guild_config SET value=%s WHERE key=%s', (json.dumps({'quem': ['jogo:fabi']}), auto_purge.FALTA_LIGAR))
    await clicar(PUXADOR)
    it = await clicar(VICE, LOGS, LOGS.ultima)
    checar('Ninguém faltou' in it.texto and not it.respostas[-1][2], 'nada para conferir, e quem veio não conta como "sem registro"')

    print('\n-- evento sem CTA no título')
    evento(titulo='Full push 25')
    na_call(PUXADOR, CAIO)
    await clicar(PUXADOR)
    checar('não diz CTA' in LOGS.ultima.kw['embed'].description, 'a liderança é lembrada de conferir se era obrigatório')

    print('\n-- guild grande: todos os nomes cabem')
    muitos = [Pessoa(1000 + i, f'[NM] Nome{i:03}', 'Membro') for i in range(160)]
    GUILD.members.extend(muitos)
    evento(inscritos=muitos[:30])
    na_call(PUXADOR)
    await clicar(PUXADOR)
    checar(len(LOGS.ultima.kw['embed'].description) <= 4096, 'o resumo cabe na mensagem')
    tela = (await clicar(VICE, LOGS, LOGS.ultima)).tela
    vistos, paginas = {}, 0
    for paginas in range(1, 9):
        checar(len(selects(tela)) <= 4 and all(1 <= len(s.options) <= 25 and s.max_values == len(s.options) and s.min_values == 0
                                               for s in selects(tela)), f'página {paginas}: dentro do limite do Discord')
        vistos.update(opcoes(tela))
        proxima = Clique(VICE, LOGS)
        await botao(tela, 'Mais nomes').callback(proxima)
        tela = proxima.tela
        if set(opcoes(tela)) <= set(vistos):
            break
    checar({f'Nome{i:03}' for i in range(160)} <= set(vistos), f'os 160 nomes aparecem, em {paginas} páginas')
    checar(sum(o.default for o in vistos.values()) == 30, 'os 30 inscritos que faltaram vêm marcados, mesmo passando de uma lista')
    fim = Clique(VICE, LOGS)
    await botao(tela, 'Continuar').callback(fim)
    checar('30 advertências' in fim.texto, 'o que está marcado em outra página vale')

    print('\n-- evento apagado no site')
    sql('DELETE FROM scheduled_events')
    checar('apagado' in (await clicar(VICE, LOGS, LOGS.ultima)).texto, 'o botão explica em vez de dar erro')


asyncio.run(tudo())
for t in ('chamadas', 'advertencias', 'advertencia_fila', 'slot_assignments', 'scheduled_events'):
    sql(f'DELETE FROM {t}')
sql("DELETE FROM guild_config WHERE key LIKE 'personagem:%' OR key IN ('channel_logs', 'falta_ligar')")
if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: a chamada do CTA vai do botão à DM, e só com o sim da liderança')