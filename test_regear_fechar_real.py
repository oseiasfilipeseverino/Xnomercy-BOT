"""Cancelar ao fechar e devolver ao reabrir, num Postgres de verdade (BUG-R1).

Roda por testes_banco.py; sem DATABASE_URL, pula. O test_regear_fechar.py cobre os
botões. Este confere o SQL: fechar guarda o estado e as mortes do pedido, e reabrir
devolve. Morte que entrou em outro pedido nesse meio tempo não volta: o pedido
volta para "enviado" e a staff aprova de novo.
Uso:  python testes_banco.py test_regear_fechar_real.py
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
import regear as R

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
CANAL, OUTRO = '900001', '900002'


def novo_pedido(canal, status, mortes):
    pid = R.criar_pedido(canal, '1', 'Fulano')
    q('UPDATE regear_pedidos SET status=%s WHERE id=%s', (status, pid))
    for m in mortes:
        q("INSERT INTO regear_itens (pedido_id, tipo, titulo, tier, morte_id) VALUES (%s, 'build', 'x', 8, %s)",
          (pid, m))
    return pid


def status(pid):
    return q('SELECT status FROM regear_pedidos WHERE id=%s', (pid,), 'one')[0]


def mortes(pid):
    return sorted((r[0] for r in q('SELECT morte_id FROM regear_itens WHERE pedido_id=%s', (pid,), 'all')),
                  key=lambda x: (x is None, x))


try:
    pid = novo_pedido(CANAL, 'aprovado', [555, 556])
    checar(R.status_do_canal(CANAL) == 'aprovado', 'status_do_canal le o pedido do ticket')
    checar(R.status_do_canal('999999') is None, 'canal sem pedido: None')

    print('-- fechar cancela e guarda')
    antes = R.cancelar_por_canal(CANAL)
    checar(antes == 'aprovado', f'cancelar devolve o estado de antes ({antes!r})')
    checar(status(pid) == 'cancelado' and mortes(pid) == [None, None], 'pedido cancelado e mortes livres')

    print('\n-- reabrir devolve')
    r = R.restaurar_por_canal(CANAL)
    checar(r == (pid, 'aprovado', 0), f'volta para aprovado, sem conflito ({r})')
    checar(status(pid) == 'aprovado' and mortes(pid) == [555, 556], 'status e mortes de volta')
    checar(R.restaurar_por_canal(CANAL) is None, 'reabrir de novo não faz nada')

    print('\n-- morte que entrou em outro pedido')
    R.cancelar_por_canal(CANAL)
    outro = novo_pedido(OUTRO, 'enviado', [556])
    r = R.restaurar_por_canal(CANAL)
    checar(r == (pid, 'enviado', 1), f'volta para enviado, 1 morte presa ({r})')
    checar(mortes(pid) == [555, None] and mortes(outro) == [556], 'a morte fica no outro pedido')

    print('\n-- pedido cancelado antes desta correção')
    q('DELETE FROM regear_itens WHERE pedido_id IN (%s, %s)', (pid, outro))
    q('DELETE FROM regear_pedidos WHERE id IN (%s, %s)', (pid, outro))
    velho = novo_pedido(CANAL, 'cancelado', [])
    checar(R.restaurar_por_canal(CANAL) is None, 'sem o estado de antes guardado: não inventa')

    print('\n-- staff fecha pedido aprovado: fica no canal de logs')
    q('DELETE FROM regear_pedidos WHERE id=%s', (velho,))
    pid = novo_pedido(CANAL, 'aprovado', [557])
    db.set_config('channel_logs', '77')
    logs = []

    class CanalLog:
        async def send(self, texto, **kw):
            logs.append(texto)

    async def nada(*a, **k):
        return None

    R.atualizar_lista = nada
    R.pedir_lista = lambda guild: None     # redesenho à parte (OPS-05): test_regear_lista
    guild = types.SimpleNamespace(get_channel=lambda i: CanalLog() if i == 77 else None)
    canal = types.SimpleNamespace(id=int(CANAL), mention='#ticket')
    asyncio.run(R.ao_fechar_ticket(canal, guild, 'Beltrano'))
    checar(any('Beltrano' in t and f'#{pid}' in t and 'aprovado' in t and 'Reabr' in t for t in logs),
           f'log diz quem fechou, o pedido e como voltar ({logs})')
finally:
    q('DELETE FROM regear_itens WHERE pedido_id IN (SELECT id FROM regear_pedidos WHERE channel_id IN (%s, %s))',
      (CANAL, OUTRO))
    q('DELETE FROM regear_pedidos WHERE channel_id IN (%s, %s)', (CANAL, OUTRO))

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: fechar guarda o pedido e reabrir devolve')
