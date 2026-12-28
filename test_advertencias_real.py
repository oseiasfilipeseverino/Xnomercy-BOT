"""Regra dos 30 dias das advertências num Postgres de verdade (roda por testes_banco.py).

Sem DATABASE_URL, pula. test_advertencias.py cobre os comandos com banco de mentira;
este confere no SQL que a falta com mais de 30 dias deixa de contar (regra anunciada
em 11/12/2026) em registrar, listar, remover e na contagem da fila do Claude. E que o
pedido da fila interrompido por um reinício é retomado sem repetir falta.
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


NICK, OUTRO = 'TesteTrintaDias', 'TesteDigitado'


def sql(comando, args=()):
    conn = db.get_connection()
    try:
        c = conn.cursor()
        AD._criar_tabela(c)
        c.execute(comando, args)
        conn.commit()
    finally:
        db.release(conn)


def um_valor(consulta):
    conn = db.get_connection()
    try:
        c = conn.cursor()
        c.execute(consulta)
        return c.fetchone()[0]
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

    # A liderança diz de quem é a falta (nick sem vínculo no registro).
    AD._registrar(OUTRO, '', 'nova', 'teste')
    total = AD._passar_para(OUTRO.upper(), NICK, '55')
    checar(total == 2, f'a falta passa para a contagem da pessoa apontada ({total}, esperado 2)')
    checar(AD._listar(OUTRO) == (), f'e sai do nick digitado ({AD._listar(OUTRO)})')
    checar(AD._passar_para(OUTRO, NICK, '55') is None, 'falta que ja foi passada ou removida: nada a passar')
    checar(AD._passar_para(NICK, 'Mais Um', '56') == 1 and AD._listar(NICK)[0][1] == 1,
           'so mexe em falta sem dono: a que ja e de alguem fica')

    print('\n-- a vencida é histórico: não se remove nem muda de dono (BUG-E5)')
    sql('DELETE FROM advertencias')
    sql("INSERT INTO advertencias (player, created_at) VALUES (%s, NOW() - INTERVAL '31 days')", (NICK,))
    resto = AD._remover_ultima(NICK)
    checar(resto is None and um_valor('SELECT count(*) FROM advertencias') == 1,
           f'só tem vencida: avisa que não tem, e o histórico fica ({resto})')
    checar(AD._passar_para(NICK, OUTRO, '55') is None, 'e "Quem é?" não ressuscita falta vencida')

    print('\n-- a data sai no horário de Brasília')
    # 01:30 de amanhã em UTC ainda é 22:30 de hoje em Brasília.
    sql('DELETE FROM advertencias')
    sql("INSERT INTO advertencias (player, created_at) VALUES (%s, date_trunc('day', NOW() AT TIME ZONE 'UTC') "
        "- INTERVAL '3 days' + INTERVAL '1 hour 30 minutes')", (NICK,))
    esperado = um_valor("SELECT to_char((NOW() AT TIME ZONE 'UTC')::date - 4, 'DD/MM')")
    um, todos = AD._listar(NICK), AD._listar()
    checar(f'{um[0][2]:%d/%m}' == esperado and f'{todos[0][2]:%d/%m}' == esperado,
           f'falta das 22h30 mostra o dia certo ({um[0][2]:%d/%m}, esperado {esperado})')

    conn = db.get_connection()
    AD._criar_fila(conn.cursor())
    conn.commit()
    db.release(conn)
    sql('DELETE FROM advertencia_fila')
    pedido = "INSERT INTO advertencia_fila (nicks, motivo, autor, status, created_at, done_at) VALUES "
    sql(pedido + "('Ana', 'CTA', 'Lider', 'feito', '2026-12-11 01:30', NULL)")
    conn = db.get_connection()
    try:
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            advertencia_fila.ver(conn.cursor(), 1)
    finally:
        db.release(conn)
    checar('10/12 22:30' in saida.getvalue(), f'e na lista de pedidos do Claude também ({saida.getvalue().strip()!r})')

    print('\n-- pedido que ficou em "enviando" num reinício (BUG-E6)')
    sql('DELETE FROM advertencias')
    sql('DELETE FROM advertencia_fila')
    sql(pedido + "('Ana, Bia, Caio', 'CTA de ontem', 'Lider', 'pendente', NOW() - INTERVAL '2 hours', NULL)")
    p = AD._tirar_da_fila()
    checar(p is not None and p[1:] == ({'Ana': '', 'Bia': '', 'Caio': ''}, 'CTA de ontem', 'Lider', []), f'pedido novo sai da fila ({p})')
    checar(AD._tirar_da_fila() is None, 'e não sai de novo: no deploy o bot antigo ainda pode estar enviando')
    AD._registrar('Ana', '1', 'CTA de ontem', 'Lider')
    AD._registrar('bia', '2', 'CTA de ontem', 'Lider')
    AD._registrar('Caio', '3', 'outro motivo', 'Lider')
    AD._registrar('Davi', '4', 'CTA de ontem', 'Lider')         # de outro pedido com o mesmo motivo
    sql("UPDATE advertencia_fila SET done_at = NOW() - INTERVAL '11 minutes'")
    p = AD._tirar_da_fila()
    checar(p is not None and p[4] == ['Ana', 'bia'],
           f'parado há mais de 10 min: volta, dizendo quem já foi gravado nele ({p})')
    checar(AD._tirar_da_fila() is None, 'e só uma vez')
    AD._fechar_pedido(p[0], 'feito')
    checar(AD._tirar_da_fila() is None and um_valor("SELECT status FROM advertencia_fila") == 'feito', 'fechado, não volta')
    sql('DELETE FROM advertencia_fila')
    sql(pedido + "('Ana', 'x', 'Lider', 'enviando', NOW() - INTERVAL '20 minutes', NULL)")
    checar((AD._tirar_da_fila() or [0, 0])[1] == {'Ana': ''}, 'pedido preso de antes desta correção também volta')
    sql('DELETE FROM advertencia_fila')
    sql(pedido + "('Ana', 'x', 'Lider', 'enviando', NOW() - INTERVAL '25 hours', NULL)")
    checar(AD._tirar_da_fila() is None, 'preso há mais de 1 dia: não manda DM atrasada')

    print('\n-- pedido da chamada de CTA: já vem com a pessoa de cada nick (C-01)')
    sql('DELETE FROM advertencias')
    sql('DELETE FROM advertencia_fila')
    sql('ALTER TABLE advertencia_fila DROP COLUMN donos')       # como está o banco no ar
    AD._criar_tabelas()
    conn = db.get_connection()
    AD.por_na_fila(conn.cursor(), {'Lobo Mau': '31', 'semregistro': ''}, 'CTA', 'Lider')
    conn.commit()
    db.release(conn)
    p = AD._tirar_da_fila()
    checar(p is not None and p[1] == {'Lobo Mau': '31', 'semregistro': ''}, f'apelido com espaço continua um nome só ({p})')
    AD._registrar('Lobo Mau', '31', 'CTA', 'Lider')
    sql("UPDATE advertencia_fila SET done_at = NOW() - INTERVAL '11 minutes'")
    p = AD._tirar_da_fila()
    checar(p is not None and p[4] == ['Lobo Mau'], f'e é reconhecido quando o pedido volta depois de um reinício ({p})')
finally:
    sql('DELETE FROM advertencias WHERE LOWER(player) IN (LOWER(%s), LOWER(%s), %s)', (NICK, OUTRO, 'mais um'))

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: advertencia com mais de 30 dias deixa de contar')
