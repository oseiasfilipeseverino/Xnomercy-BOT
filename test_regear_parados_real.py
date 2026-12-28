"""Pedido recusado e não reenviado também lembra e fecha (BUG-R10), num Postgres de verdade.

Antes, só o pedido "montando" entrava em pedidos_parados: o recusado ficava aberto
para sempre e prendia a morte. Agora o recusado conta da hora da recusa (não da
abertura, senão um pedido antigo fecharia no minuto em que fosse recusado).
Roda por testes_banco.py; sem DATABASE_URL, pula. O test_regear.py cobre as
mensagens do laço.
Uso:  python testes_banco.py test_regear_parados_real.py
"""
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))

if not os.environ.get('DATABASE_URL'):
    print('PULADO: sem DATABASE_URL')
    sys.exit(0)

import database as db  # noqa: E402
import regear as R  # noqa: E402

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


def q(sql, args=(), fetch=None):
    conn = db.get_connection()
    try:
        c = conn.cursor()
        c.execute(sql, args)
        r = c.fetchall() if fetch == 'all' else (c.fetchone() if fetch == 'one' else None)
        conn.commit()
        return r
    finally:
        db.release(conn)


db.init_db()
R.init_tabelas()
q("DELETE FROM regear_pedidos WHERE channel_id LIKE '9100%%'")


def novo(canal, status, horas_aberto):
    pid = R.criar_pedido(canal, '1', 'Fulano')
    q("UPDATE regear_pedidos SET status=%s, created_at=NOW() - make_interval(hours => %s) WHERE id=%s",
      (status, horas_aberto, pid))
    return pid


def parado(pid):
    """A linha do pedido em pedidos_parados, ou None."""
    return next((p for p in R.pedidos_parados() if p[0] == pid), None)


def recusado_ha(pid, horas):
    q('UPDATE regear_pedidos SET recusado_em=NOW() - make_interval(hours => %s) WHERE id=%s', (horas, pid))


# O que já funcionava continua: montando há 30 h lembra, há 50 h fecha.
m = novo('910001', 'montando', 30)
checar(parado(m) is not None and parado(m)[3] is False, 'montando há 30 h: lembra, não fecha')

# Recusado agora, num pedido aberto há 100 h: não fecha na hora.
r = novo('910002', 'enviado', 100)
q('UPDATE regear_pedidos SET lembrete_em=NOW() - make_interval(hours => 90) WHERE id=%s', (r,))
checar(R.recusar(r, 'falta o print'), 'recusar funciona')
lembrete = q('SELECT lembrete_em FROM regear_pedidos WHERE id=%s', (r,), 'one')[0]
checar(lembrete is None, 'recusar zera o lembrete de quando montava (o recusado ganha o dele)')
checar(parado(r) is None, 'recusado agora: nada ainda (conta da recusa, não da abertura)')

recusado_ha(r, 30)
p = parado(r)
checar(p is not None and p[3] is False and p[4] == 'recusado',
       f'recusado há 30 h sem reenvio: lembra, não fecha ({p})')
checar(R.marcar_lembrete(r), 'marca o lembrete')
checar(parado(r) is None, 'já lembrado: não lembra de novo')
recusado_ha(r, 50)
p = parado(r)
checar(p is not None and p[3] is True and p[4] == 'recusado', f'recusado há 50 h: fecha ({p})')

# V3-10: a staff reabre o ticket que o bot fechou por prazo. Antes, a volta seguinte (10 min) fechava de novo.
for canal, estado in (('910004', 'montando'), ('910005', 'recusado')):
    x = novo(canal, estado, 60)
    recusado_ha(x, 60)
    q('UPDATE regear_pedidos SET lembrete_em=NOW() - make_interval(hours => 30) WHERE id=%s', (x,))
    checar(parado(x)[3] is True, f'{estado} há 60 h: fecha')
    R.cancelar_por_canal(canal)
    R.restaurar_por_canal(canal)
    checar(parado(x) is None, f'{estado} reaberto: a conta recomeça, não fecha na volta seguinte ({parado(x)})')
    passaram = lambda h: q('UPDATE regear_pedidos SET reaberto_em=NOW() - make_interval(hours => %s) WHERE id=%s', (h, x))
    passaram(25)
    checar(parado(x) is not None and parado(x)[3] is False, f'{estado} reaberto há 25 h: lembra de novo ({parado(x)})')
    passaram(49)
    checar(parado(x) is not None and parado(x)[3] is True, f'{estado} reaberto há 49 h: aí fecha ({parado(x)})')

# Reenviado sai da lista.
checar(R.enviar(r), 'reenviar funciona')
checar(parado(r) is None, 'reenviado: sai dos parados')

# Recusado de antes da mudança (sem a hora da recusa) passa a contar do deploy.
v = novo('910003', 'recusado', 200)
q('ALTER TABLE regear_pedidos DROP COLUMN IF EXISTS recusado_em')
R.init_tabelas()
em = q('SELECT recusado_em IS NOT NULL, recusado_em > NOW() - interval \'1 minute\' '
       'FROM regear_pedidos WHERE id=%s', (v,), 'one')
checar(em == (True, True) or em == [True, True], f'recusado antigo ganha a hora do deploy ({em})')
checar(parado(v) is None, 'recusado antigo não fecha no deploy')

q("DELETE FROM regear_pedidos WHERE channel_id LIKE '9100%%'")
print()
if falhas:
    print(f'{len(falhas)} falha(s)')
    sys.exit(1)
print('OK: recusado e não reenviado lembra e fecha')
