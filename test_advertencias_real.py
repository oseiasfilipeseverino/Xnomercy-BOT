"""Regra dos 30 dias das advertências num Postgres de verdade (roda por testes_banco.py).

Sem DATABASE_URL, pula. test_advertencias.py cobre os comandos com banco de mentira;
este confere no SQL que a falta com mais de 30 dias deixa de contar (regra anunciada
em 11/12/2026) em registrar, listar, remover e na contagem da fila do Claude.
Uso:  python testes_banco.py test_advertencias_real.py
"""
import contextlib
import io
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))

if not os.environ.get('DATABASE_URL'):
    print('PULADO: sem DATABASE_URL')
    sys.exit(0)

import database as db
import advertencias as AD
import advertencia_fila

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


NICK = 'TesteTrintaDias'


def sql(comando, args=()):
    conn = db.get_connection()
    try:
        c = conn.cursor()
        AD._criar_tabela(c)
        c.execute(comando, args)
        conn.commit()
    finally:
        db.release(conn)


db.init_db()
sql('DELETE FROM advertencias WHERE LOWER(player)=LOWER(%s)', (NICK,))
# Duas faltas vencidas (40 e 31 dias) e uma valendo (5 dias).
for dias in (40, 31, 5):
    sql("INSERT INTO advertencias (player, motivo, created_at) VALUES (%s, 'x', NOW() - %s * INTERVAL '1 day')",
        (NICK, dias))
try:
    total = AD._registrar(NICK, '', 'nova', 'teste')
    checar(total == 2, f'registrar conta so as dos ultimos 30 dias ({total}, esperado 2)')
    um = AD._listar(NICK)
    checar(len(um) == 1 and um[0][1] == 2, f'listar um nick mostra 2 ({um})')
    todos = {p.lower(): n for p, n, _ in AD._listar()}
    checar(todos.get(NICK.lower()) == 2, f'listar todos mostra 2 ({todos.get(NICK.lower())})')

    conn = db.get_connection()
    try:
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            advertencia_fila.contagem(conn.cursor())
    finally:
        db.release(conn)
    checar(f'{NICK}: 2/3' in saida.getvalue(), f'contagem da fila do Claude mostra 2/3 ({saida.getvalue().strip()!r})')

    resto = AD._remover_ultima(NICK)
    checar(resto == 1, f'remover a ultima deixa 1 valendo ({resto})')
finally:
    sql('DELETE FROM advertencias WHERE LOWER(player)=LOWER(%s)', (NICK,))

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: advertencia com mais de 30 dias deixa de contar')
