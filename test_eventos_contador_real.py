"""Contador dos eventos do bot e os 9 eventos antigos (BUG-D1, parte 1), num Postgres de verdade.

Os eventos do bot (tabela events) e os do site (scheduled_events) guardam os
participantes na mesma tabela, event_participants, só pelo número: quem recebeu no
split do evento #7 do site virava participante do evento #7 do bot. Agora:
- os eventos novos do bot nascem a partir de 1.000.000, e o init_db garante isso a
  cada boot (uma restauração põe o contador no maior id da cópia);
- os 9 eventos do bot que ainda aceitavam /depositar_evento em 19/12 ficam
  encerrados sem depósito (decisão da liderança, 20/12). O #5 e o #10, que esperavam
  aprovação, também: um era teste, e o outro foi pago por fora (22/12).

Roda por testes_banco.py; sem DATABASE_URL, pula.
Uso:  python testes_banco.py test_eventos_contador_real.py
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


def init_db_com_log():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        db.init_db()
    return buf.getvalue()


ANTIGOS = (1, 4, 8, 11, 14, 15, 16, 17, 18)          # status 'finished' em 19/12
OUTROS = {2: 'approved', 5: 'pending', 10: 'pending', 19: 'finished', 20: 'active', 21: 'pending'}
TODOS = ANTIGOS + tuple(OUTROS)
db.init_db()
try:
    print('-- contador')
    eid = db.create_event('g', 'c1', 'Criador', 'Teste contador')
    checar(eid >= 1_000_000, f'evento novo do bot nasce a partir de 1.000.000 ({eid})')

    print('\n-- depois de uma restauração (contador no maior id da cópia)')
    q("SELECT setval(pg_get_serial_sequence('events', 'id'), 18)")
    db.init_db()
    eid2 = db.create_event('g', 'c1', 'Criador', 'Teste contador 2')
    checar(eid2 >= 1_000_000 and eid2 != eid, f'o init_db sobe o contador de novo ({eid2}, antes {eid})')

    print('\n-- os 9 eventos antigos')
    q('DELETE FROM events WHERE id = ANY(%s)', (list(TODOS),))
    for i in TODOS:
        q("INSERT INTO events (id, guild_id, creator_id, creator_name, title, status) "
          "VALUES (%s, 'g', 'c1', 'Criador', 'Antigo', %s)", (i, OUTROS.get(i, 'finished')))
    log = init_db_com_log()
    st = dict(q('SELECT id, status FROM events WHERE id = ANY(%s)', (list(TODOS),), 'all'))
    checar(all(st[i] == 'closed' for i in ANTIGOS), f'os 9 ficam encerrados ({st})')
    checar(st[2] == 'approved' and st[21] == 'pending', 'aprovado e outro pendente não mudam')
    for i, motivo in ((5, 'teste'), (10, 'pago por fora')):
        checar(st[i] == 'closed', f'o #{i} ({motivo}), que ficou pendente, é encerrado')
        checar(not db.approve_event(i, 'Líder', 1), f'e o botão Aprovar antigo do #{i} não paga mais')
    checar(st[19] == 'finished' and st[20] == 'active', 'evento fora da lista não muda')
    checar(not db.deposit_event(1, 100.0, 0.0, 100.0), '/depositar_evento recusa um dos 9')
    checar('11 evento' in log and '#5,' in log and '#10,' in log and '#18' in log and '#21' not in log, f'o log diz o que foi encerrado ({log.strip()!r})')

    print('\n-- rodar de novo não mexe')
    antes = q('SELECT id, status, approved_by, approved_at FROM events WHERE id = ANY(%s) ORDER BY id',
              (list(TODOS),), 'all')
    log2 = init_db_com_log()
    depois = q('SELECT id, status, approved_by, approved_at FROM events WHERE id = ANY(%s) ORDER BY id',
               (list(TODOS),), 'all')
    checar(antes == depois, 'nada muda na 2ª vez')
    checar('encerr' not in log2, f'e o log fica quieto ({log2.strip()!r})')
    q("UPDATE events SET status='rejected' WHERE id = 10")
    db.init_db()
    checar(q('SELECT status FROM events WHERE id = 10', (), 'one')[0] == 'rejected', 'se alguém já recusou o #10 pelo botão, fica recusado')
finally:
    q("DELETE FROM events WHERE id = ANY(%s) OR title LIKE 'Teste contador%%'", (list(TODOS),))

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: eventos do bot não colidem mais com os do site')
