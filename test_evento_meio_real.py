"""Postar, apagar e reabrir evento com o Discord ou o banco falhando em cada passo.

Revisão de 28/12:
- V3-04: o que falhasse depois de a mensagem e o tópico saírem fazia o bot postar tudo de
  novo sem apagar os primeiros: 2 mensagens, 2 tópicos, e o ping ficava no tópico morto.
- V3-05: Cancelar ou Apagar no site enquanto o bot postava se perdia ('waiting' por cima), e
  apagar com o Discord fora tirava o evento do banco e deixava o tópico no Discord.
- V3-06: canal que não existe mais era tentado a cada 10 s para sempre, sem avisar ninguém.

De verdade: o banco e as tarefas do bot. De mentira: o Discord.
Uso:  python testes_banco.py test_evento_meio_real.py
"""
import asyncio
import contextlib
import io
import json
import os
import pathlib
import sys
import types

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
import database
import scheduled_events as se

conn = database.get_connection()
conn.autocommit = True
k = conn.cursor()


def sql(q, a=()):
    k.execute(q, a)
    return k.fetchall() if k.description else None


def erro(status):
    classe = {403: discord.Forbidden, 404: discord.NotFound}.get(status, discord.HTTPException)
    return classe(types.SimpleNamespace(status=status, reason='x'), 'x')


class Caiu(BaseException):
    """O processo morreu aqui: nenhum `except Exception` do bot vê."""


class Discord_:
    """O que existe no Discord. `quebra`: {passo: [erros, um por vez]}; `durante`: {passo: função}."""
    def __init__(self):
        self.mensagens, self.topicos, self.pings, self.instrucoes = {}, {}, 0, 0
        self.dms, self.logs, self.canais = [], [], {1}
        self.quebra, self.durante, self.passos, self._id = {}, {}, [], 100

    def passo(self, nome):
        self.passos.append(nome)
        if nome in self.durante:
            self.durante.pop(nome)()
        if self.quebra.get(nome):
            raise self.quebra[nome].pop(0)


class Topico:
    def __init__(self, d, i):
        self.d, self.id = d, i

    async def send(self, *a, **kw):
        self.d.passo('instrucoes')
        self.d.instrucoes += 1

    async def delete(self):
        self.d.passo('apagar topico')
        if self.d.topicos.pop(self.id, None) is None:
            raise erro(404)

    def history(self, **kw):
        async def nada():
            for m in ():
                yield m
        return nada()


class Mensagem:
    def __init__(self, d, i):
        self.d, self.id = d, i

    async def create_thread(self, **kw):
        self.d.passo('criar topico')
        self.d.topicos[self.id] = 1           # no Discord o tópico tem o id da mensagem dele
        return Topico(self.d, self.id)

    async def delete(self):
        self.d.passo('apagar mensagem')
        if self.d.mensagens.pop(self.id, None) is None:
            raise erro(404)

    async def edit(self, **kw):
        pass


class Canal:
    def __init__(self, d):
        self.d = d

    async def send(self, content=None, **kw):
        self.d.passo('mandar mensagem')
        self.d._id += 1
        self.d.mensagens[self.d._id] = content
        self.d.pings += '@everyone' in (content or '')
        return Mensagem(self.d, self.d._id)

    async def fetch_message(self, i):
        self.d.passo('buscar mensagem')
        if i not in self.d.mensagens:
            raise erro(404)
        return Mensagem(self.d, i)


class Bot:
    def __init__(self, d):
        async def dm(texto, **kw):
            d.dms.append(texto)
        self.d = d
        puxador = types.SimpleNamespace(name='puxador.teste', send=dm)
        self.guilds = [types.SimpleNamespace(id=9, name='Servidor de teste', members=[puxador], emojis=[],
                                             get_channel=self.get_channel, unavailable=False)]

    def get_guild(self, i):
        return self.guilds[0]

    def get_channel(self, i):
        if i == 50:
            async def send(texto, **kw):
                self.d.logs.append(texto)
            return types.SimpleNamespace(send=send)
        if i in self.d.topicos:
            return Topico(self.d, i)
        return Canal(self.d) if i in self.d.canais else None

    async def fetch_channel(self, i):
        self.d.passo('buscar canal')
        raise erro(404)


se.tasks.Loop.start = lambda self, *a, **kw: None      # as tarefas rodam quando o teste chama
se.ScheduledEventsCog._conferir_paineis_depois_do_deploy = lambda self, *a: asyncio.sleep(0)
database.set_config('channel_logs', '50')
# Outro teste pode ter deixado um evento na fila: ele sairia aqui e contaria como repetido.
sql("UPDATE scheduled_events SET status='finished'")

# Falhas do banco: {função: [erros, um por vez]}.
banco_quebra = {}
_run_db = database.run_db


async def run_db(fn, *a, **kw):
    if banco_quebra.get(fn.__name__):
        raise banco_quebra[fn.__name__].pop(0)
    return await _run_db(fn, *a, **kw)
database.run_db = run_db


def novo_evento(status='pending_post', canal='1'):
    return sql("INSERT INTO scheduled_events (title,description,channel_id,slots,scheduled_time,created_by,"
               "status,ping_type,ping_role_id) VALUES ('CTA','',%s,%s,'2099-12-29T20:00','puxador.teste',%s,"
               "'everyone','') RETURNING id", (canal, json.dumps([{'name': 'a'}]), status))[0][0]


def no_banco(eid):
    r = sql('SELECT status, thread_id, message_id FROM scheduled_events WHERE id=%s', (eid,))
    return tuple(r[0]) if r else None


async def voltas(cog, n):
    for _ in range(n):
        for t in ('post_pending_task', 'reopen_pending_task', 'delete_pending_task'):
            await getattr(se.ScheduledEventsCog, t).coro(cog)


def rodar(cenario):
    """Cada cenário num Discord novo. Devolve o que o bot escreveu no log."""
    banco_quebra.clear()
    d = Discord_()
    saida = io.StringIO()
    with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(saida):
        r = asyncio.run(cenario(d, se.ScheduledEventsCog(Bot(d))))
    return d, r, saida.getvalue()


def um_so_no_ar(d, eid):
    st = no_banco(eid)
    return (len(d.mensagens) == len(d.topicos) == 1 and st and st[0] == 'waiting'
            and st[1] == str(next(iter(d.topicos))) and st[2] == str(next(iter(d.mensagens))))


print('\n-- postar: falha uma vez em cada passo')
quebras = [('tudo certo', {}, {})]
quebras += [(f'Discord falha em "{p}"', {p: [erro(503)]}, {}) for p in ('mandar mensagem', 'criar topico', 'instrucoes')]
quebras += [(f'banco falha em {f} ({n}ª vez)', {}, {f: [None] * (n - 1) + [RuntimeError('banco fora')]})
            for f, n in (('guardar_post_do_evento', 1), ('guardar_post_do_evento', 2))]


def so_na_vez(lista):
    """[None, erro]: passa a primeira, falha a segunda."""
    return [e for e in lista if e is not None], lista.count(None)


for rotulo, no_discord, no_db in quebras:
    async def postar(d, cog):
        d.quebra = {p: list(v) for p, v in no_discord.items()}
        eid = novo_evento()
        for f, lista in no_db.items():
            erros, espera = so_na_vez(lista)
            real = getattr(database, f)

            def contada(*a, _real=real, **kw):
                contada.vezes += 1
                if contada.vezes == espera + 1:
                    raise erros[0]
                return _real(*a, **kw)
            contada.vezes = 0
            contada.__name__ = f
            setattr(database, f, contada)
        try:
            await voltas(cog, 3)
        finally:
            for f in no_db:
                setattr(database, f, real)
        return eid
    d, eid, log = rodar(postar)
    checar(um_so_no_ar(d, eid), f'{rotulo}: 1 mensagem e 1 tópico no ar, e o banco aponta para eles '
                                f'({len(d.mensagens)} e {len(d.topicos)}, {no_banco(eid)})')
    checar(d.pings <= 1, f'{rotulo}: o ping não sai de novo ({d.pings})')

print('\n-- o bot cai no meio e volta')
for p in ('criar topico', 'instrucoes'):
    async def cair(d, cog, p=p):
        d.quebra = {p: [Caiu()]}
        eid = novo_evento()
        with contextlib.suppress(Caiu):
            await voltas(cog, 1)
        novo = se.ScheduledEventsCog(Bot(d))
        await novo.cog_load()
        await voltas(novo, 2)
        return eid
    d, eid, log = rodar(cair)
    checar(um_so_no_ar(d, eid), f'caiu em "{p}": continua 1 mensagem e 1 tópico '
                                f'({len(d.mensagens)} e {len(d.topicos)}, {no_banco(eid)})')

print('\n-- clicaram no site enquanto o bot postava')
for p in ('mandar mensagem', 'criar topico', 'instrucoes'):
    async def apagar_durante(d, cog, p=p):
        eid = novo_evento()
        d.durante = {p: lambda: sql("UPDATE scheduled_events SET status='pending_delete' WHERE id=%s", (eid,))}
        await voltas(cog, 3)
        return eid
    d, eid, log = rodar(apagar_durante)
    checar(no_banco(eid) is None and not d.mensagens and not d.topicos,
           f'Apagar em "{p}": some do banco e do Discord ({no_banco(eid)}, {len(d.mensagens)} e {len(d.topicos)})')

    async def cancelar_durante(d, cog, p=p):
        eid = novo_evento()
        d.durante = {p: lambda: sql("UPDATE scheduled_events SET status='finished' WHERE id=%s", (eid,))}
        await voltas(cog, 3)
        return eid
    d, eid, log = rodar(cancelar_durante)
    st = no_banco(eid)
    checar(st[0] == 'finished', f'Cancelar em "{p}": continua cancelado ({st})')
    checar(bool(st[1]) == bool(d.topicos), f'Cancelar em "{p}": sem tópico solto no Discord ({st}, {d.topicos})')


async def apagar_com_dict_velho(d, cog):
    """O apagar leu o evento antes de o post terminar, e trabalha com a cópia sem os ids."""
    eid = novo_evento()
    velho = database.get_scheduled_event(eid)
    await voltas(cog, 1)
    sql("UPDATE scheduled_events SET status='deleting' WHERE id=%s", (eid,))
    await cog._delete_event(velho)
    return eid
d, eid, log = rodar(apagar_com_dict_velho)
checar(no_banco(eid) is None and not d.mensagens and not d.topicos,
       f'apagar relê o evento depois de travar ({len(d.mensagens)} e {len(d.topicos)})')

print('\n-- apagar: falha uma vez em cada passo')
for rotulo, no_discord, no_db in (
        [(f'Discord falha em "{p}"', {p: [erro(503)]}, {}) for p in ('apagar topico', 'buscar mensagem', 'apagar mensagem')]
        + [('banco falha ao apagar', {}, 'delete_scheduled_event')]):
    async def apagar(d, cog):
        eid = novo_evento()
        await voltas(cog, 1)
        sql("UPDATE scheduled_events SET status='pending_delete' WHERE id=%s", (eid,))
        d.quebra = {p: list(v) for p, v in no_discord.items()}
        real = database.delete_scheduled_event
        if no_db:
            def falha_uma_vez(i):
                database.delete_scheduled_event = real
                return False                      # é assim que ela diz que o banco falhou
            falha_uma_vez.__name__ = 'delete_scheduled_event'
            database.delete_scheduled_event = falha_uma_vez
        try:
            await voltas(cog, 3)
        finally:
            database.delete_scheduled_event = real
        return eid
    d, eid, log = rodar(apagar)
    checar(no_banco(eid) is None and not d.mensagens and not d.topicos,
           f'{rotulo}: tenta de novo e some dos dois ({no_banco(eid)}, {len(d.mensagens)} e {len(d.topicos)})')


async def apagar_sem_permissao(d, cog):
    eid = novo_evento()
    await voltas(cog, 1)
    sql("UPDATE scheduled_events SET status='pending_delete' WHERE id=%s", (eid,))
    d.quebra = {'apagar topico': [erro(403)] * 50}
    await voltas(cog, 5)
    return eid
d, eid, log = rodar(apagar_sem_permissao)
checar(no_banco(eid) is None and d.passos.count('apagar topico') == 1,
       f'sem permissão para apagar o tópico: não insiste, e o evento sai do banco ({no_banco(eid)}, {d.passos.count("apagar topico")}x)')
checar(len(d.logs) == 1 and 'CTA' in d.logs[0] and 'permissão' in d.logs[0],
       f'e o canal de logs diz que o tópico ficou lá ({d.logs})')

print('\n-- evento que não tem como sair')


async def sem_canal(d, cog):
    eid = novo_evento(canal='77')
    await voltas(cog, se.TENTATIVAS_RECUSADO + 5)
    return eid
d, eid, log = rodar(sem_canal)
st = no_banco(eid)
checar(st[0] == 'finished', f'canal apagado: para de tentar ({st})')
checar(d.passos.count('buscar canal') == se.TENTATIVAS_RECUSADO,
       f'depois de {se.TENTATIVAS_RECUSADO} tentativas ({d.passos.count("buscar canal")})')
checar(len(d.dms) == 1 and 'CTA' in d.dms[0] and 'canal' in d.dms[0] and 'não existe' in d.dms[0],
       f'quem criou recebe uma DM com o motivo ({d.dms})')
checar(len(d.logs) == 1, f'e o canal de logs também ({d.logs})')


async def sem_permissao(d, cog):
    eid = novo_evento()
    d.quebra = {'criar topico': [erro(403)] * 50}
    await voltas(cog, se.TENTATIVAS_RECUSADO + 5)
    d.quebra.clear()
    parado = no_banco(eid)[0]
    sql("UPDATE scheduled_events SET status='pending_reopen' WHERE id=%s", (eid,))   # Reabrir, no site
    await voltas(cog, 2)
    return eid, parado
d, (eid, parado), log = rodar(sem_permissao)
checar(parado == 'finished' and len(d.dms) == 1 and 'permissão' in d.dms[0] and 'Reabrir' in d.dms[0],
       f'sem permissão: para, avisa e diz como resolver ({parado}, {d.dms})')
checar(um_so_no_ar(d, eid), f'com a permissão de volta, Reabrir posta o evento ({len(d.mensagens)} e {len(d.topicos)}, {no_banco(eid)})')


async def queda_do_discord(d, cog):
    eid = novo_evento()
    d.quebra = {'mandar mensagem': [erro(503)] * (se.TENTATIVAS_RECUSADO * 3)}
    await voltas(cog, se.TENTATIVAS_RECUSADO * 3 + 1)
    return eid
d, eid, log = rodar(queda_do_discord)
checar(um_so_no_ar(d, eid) and d.dms == [], f'Discord fora por uns minutos: insiste e posta quando ele volta ({no_banco(eid)}, {d.dms})')


async def queda_longa(d, cog):
    eid = novo_evento()
    d.quebra = {'mandar mensagem': [erro(503)] * 5000}
    await voltas(cog, se.TENTATIVAS_FORA + 3)
    return eid
d, eid, log = rodar(queda_longa)
checar(no_banco(eid)[0] == 'finished' and len(d.dms) == 1 and 'Reabrir' in d.dms[0],
       f'fora por meia hora: para e avisa ({no_banco(eid)}, {len(d.dms)} DM)')

print('\n-- banco fora na hora de trocar o estado')


async def estado_devido(d, cog):
    eid = novo_evento()
    d.quebra = {'mandar mensagem': [erro(503)]}
    real, vezes = database.reivindicar_evento, []

    def falha_ao_devolver(i, de, para):
        vezes.append(para)
        if para == 'pending_post' and vezes.count('pending_post') == 1:
            raise RuntimeError('banco fora')
        return real(i, de, para)
    falha_ao_devolver.__name__ = 'reivindicar_evento'
    database.reivindicar_evento = falha_ao_devolver
    try:
        await voltas(cog, 1)
        preso = no_banco(eid)[0]
        await voltas(cog, 2)
    finally:
        database.reivindicar_evento = real
    return eid, preso
d, (eid, preso), log = rodar(estado_devido)
checar(preso == 'posting' and um_so_no_ar(d, eid),
       f'o evento não fica preso até o bot reiniciar ({preso} e depois {no_banco(eid)})')

print('\n-- reabrir')


async def cancelar_durante_a_releitura(d, cog):
    eid = novo_evento()
    await voltas(cog, 1)
    sql("UPDATE scheduled_events SET status='pending_reopen' WHERE id=%s", (eid,))
    real = database.get_slot_assignments

    def clique(i):
        database.get_slot_assignments = real
        sql("UPDATE scheduled_events SET status='finished' WHERE id=%s", (eid,))
        return real(i)
    clique.__name__ = 'get_slot_assignments'
    database.get_slot_assignments = clique
    antes = d.instrucoes
    await voltas(cog, 2)
    return eid, d.instrucoes - antes
d, (eid, avisos), log = rodar(cancelar_durante_a_releitura)
checar(no_banco(eid)[0] == 'finished' and avisos == 0,
       f'Cancelar durante a releitura vale, e o tópico não diz "reabertas" ({no_banco(eid)}, {avisos} aviso)')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    for f in falhas:
        print(f'  - {f}')
    sys.exit(1)
print('\ntudo ok')
