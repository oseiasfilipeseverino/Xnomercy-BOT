"""Depósito recusado volta para o puxador corrigir e enviar de novo, num Postgres de verdade.

Antes o evento ficava 'rejected' para sempre, e para pagar era preciso criar outro. No
site o split recusado já volta para Finalizados.

A mensagem antiga do #financeiro mostra os valores velhos e guarda a divisão velha na
memória. Se a edição dela falhar, os botões continuam ligados: eles não podem aprovar
nem recusar o envio novo.

Roda por testes_banco.py; sem DATABASE_URL, pula.
Uso:  python testes_banco.py test_recusa_volta_real.py
"""
import asyncio
import os
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

if not os.environ.get('DATABASE_URL'):
    print('PULADO: sem DATABASE_URL')
    sys.exit(0)

import database as db
import events

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


def q(sql, args=()):
    conn = db.get_connection()
    try:
        c = conn.cursor()
        c.execute(sql, args)
        r = c.fetchall() if c.description else None
        conn.commit()
        return r
    finally:
        db.release(conn)


class Mensagem:
    """No Discord de verdade a edição pode falhar; aqui falha sempre, que é o pior caso."""
    def __init__(self, texto, embed, view):
        self.texto, self.view = texto, view
        self.embeds = [embed] if embed else []
        self.titulo = embed.title if embed else ''

    async def edit(self, **kw):
        raise RuntimeError('edição falhou')


class Canal:
    def __init__(self): self.msgs = []
    async def send(self, texto=None, embed=None, view=None, **kw):
        self.msgs.append(Mensagem(texto, embed, view))


class Saida:
    def __init__(self): self.msgs = []
    async def send(self, t=None, **kw): self.msgs.append(t)
    async def send_message(self, t=None, **kw): self.msgs.append(t)
    async def defer(self, **kw): pass


def interacao(canal_id, msg=None, nome='Lider', uid=9):
    if msg is not None and msg.embeds:
        msg.embeds[0].title = msg.titulo      # a edição falhou: na tela o título é o de antes
    saida = Saida()
    return types.SimpleNamespace(
        user=types.SimpleNamespace(id=uid, display_name=nome), message=msg, channel_id=canal_id, response=saida, followup=saida,
        guild=types.SimpleNamespace(id=1, get_member=lambda i: None, get_channel=lambda i: canais.get(i)))


async def nada(*a, **kw):
    return None

FIN, EVT = 990001, 990002
canais = {FIN: Canal(), EVT: Canal()}
fin, evt = canais[FIN], canais[EVT]
events.is_financial = events.can_manage_events = lambda u: True
events._log = events.alertar_financeiro = events._update_event_embed = nada
status = lambda e: q('SELECT status FROM events WHERE id=%s', (e,))[0][0]
saldos = lambda: {n: int(db.get_player_balance(d) or 0) for d, n in (('990011', 'Ana'), ('990012', 'Bia'))}


async def depositar(cog, valor):
    i = interacao(EVT, nome='Puxador', uid=990900)
    await cog.depositar.callback(cog, i, valor, '0')
    return i.followup.msgs[-1]


async def clicar(view, botao, msg):
    i = interacao(FIN, msg)
    await getattr(view, botao).callback(i)
    return i.followup.msgs[-1]


async def rodar():
    cog = events.EventsCog(types.SimpleNamespace(add_view=lambda v: None))
    eid = db.create_event('1', '990900', 'Puxador', 'Teste recusa')
    q("UPDATE events SET channel_id=%s, status='finished' WHERE id=%s", (str(EVT), eid))
    db.add_event_participant(eid, '990011', 'Ana', 100.0)
    db.add_event_participant(eid, '990012', 'Bia', 100.0)

    print('-- recusar devolve o evento')
    await depositar(cog, '1000000')
    velha = fin.msgs[-1]
    checar(status(eid) == 'pending' and 'envio' not in velha.titulo, f'1º envio, sem número no título ({velha.titulo!r})')
    r = await clicar(velha.view, 'recusar', velha)
    checar(status(eid) == 'finished', f'recusado volta para finalizado ({status(eid)})')
    checar('/depositar_evento' in r, f'quem recusou lê que o puxador pode reenviar ({r!r})')
    checar('Não consegui avisar' not in r, 'e não lê que o aviso falhou')
    aviso = evt.msgs[-1].texto if evt.msgs else ''
    checar('<@990900>' in aviso and 'Lider' in aviso and '/depositar_evento' in aviso, f'o puxador é avisado no canal do evento ({aviso!r})')
    checar(not any(q('SELECT approved_by, approved_at FROM events WHERE id=%s', (eid,))[0]), 'e o evento não fica com cara de aprovado')

    print('\n-- corrigir e enviar de novo')
    i = interacao(EVT, nome='Puxador', uid=990900)
    await cog.atualizar_participacao.callback(cog, i, types.SimpleNamespace(id=990012, display_name='Bia'), 50)
    checar([float(p['share']) for p in db.get_event_participants(eid) if p['username'] == 'Bia'] == [50.0], '/atualizar_participacao volta a valer')
    await depositar(cog, '2000000')
    nova = fin.msgs[-1]
    checar(nova is not velha and status(eid) == 'pending' and '2º envio' in nova.titulo, f'o 2º envio diz que é o 2º ({nova.titulo!r})')

    print('\n-- a mensagem antiga não manda no envio novo')
    for quando, view in (('na memória', velha.view), ('depois de um restart', events.ApproveDepositView())):
        for botao in ('aprovar', 'recusar'):
            r = await clicar(view, botao, velha)
            checar(status(eid) == 'pending' and saldos() == {'Ana': 0, 'Bia': 0} and r == events.JA_RESOLVIDO,
                   f'{botao} na antiga, {quando}: nada muda ({status(eid)}, {saldos()}, {r!r})')

    print('\n-- a nova paga uma vez, com os valores novos')
    esperado = {p['username']: v for p in nova.view.participants for v in [nova.view.distribution[p['discord_id']]]}
    await clicar(events.ApproveDepositView(), 'aprovar', nova)      # como depois de um restart
    checar(status(eid) == 'approved' and saldos() == esperado and esperado['Ana'] > esperado['Bia'] > 0, f'paga a divisão nova ({saldos()}, esperado {esperado})')
    await clicar(nova.view, 'aprovar', nova)
    checar(saldos() == esperado, 'o 2º clique não paga de novo')
    n = len(fin.msgs)
    r = await depositar(cog, '3000000')
    checar(len(fin.msgs) == n and r == events.JA_DEPOSITADO, f'aprovado não aceita outro envio ({r!r})')

    print('\n-- a cada recusa, um número a mais')
    e2 = db.create_event('1', '990900', 'Puxador', 'Teste recusa 2')
    checar([db.deposit_event(e2, 10, 0, 10), db.reject_event(e2, 1), db.deposit_event(e2, 10, 0, 10), db.reject_event(e2, 1),
            db.reject_event(e2, 2), db.deposit_event(e2, 10, 0, 10)] == [1, True, 2, False, True, 3], 'o banco conta os envios e recusa só o atual')
    checar(not db.deposit_event(e2, 10, 0, 10), 'pendente não aceita outro envio')
    checar(not db.approve_event(e2, 'L', 2) and db.approve_event(e2, 'L', 3), 'e aprova só o atual')

    print('\n-- sem o canal do evento, a recusa vale igual')
    e3 = db.create_event('1', '990900', 'Puxador', 'Teste recusa 3')
    q("UPDATE events SET channel_id='990777', status='finished' WHERE id=%s", (e3,))
    db.deposit_event(e3, 10, 0, 10)
    r = await clicar(events.ApproveDepositView(e3), 'recusar', velha)
    checar(status(e3) == 'finished' and '/depositar_evento' in r, f'recusa e responde ({status(e3)}, {r!r})')
    checar('Não consegui avisar' in r, 'e diz que o puxador não foi avisado')


db.init_db()
antes = db.get_config('channel_financeiro')
db.set_config('channel_financeiro', str(FIN))
try:
    asyncio.run(rodar())
finally:
    db.set_config('channel_financeiro', antes)
    q("DELETE FROM event_participants WHERE event_id IN (SELECT id FROM events WHERE title LIKE 'Teste recusa%%')")
    q("DELETE FROM events WHERE title LIKE 'Teste recusa%%'")
    q("DELETE FROM transactions WHERE discord_id IN ('990011', '990012')")
    q("DELETE FROM players WHERE discord_id IN ('990011', '990012')")

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: depósito recusado volta, e só o envio atual paga')