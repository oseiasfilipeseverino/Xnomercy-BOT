"""Peça digitada que o bot divide não desloca a marca de compra das outras (BUG-R3).

O resolver_digitados troca a peça digitada ("Elmo X / Bota Y") pelas peças do
catálogo, e as seguintes mudam de posição. A marca de compra (feita no site) é
por posição: antes ficava apontando para a peça errada. Agora cada marca vai com
a sua peça, como no site (db.remapear_marcas). Postgres de verdade.
Uso: python testes_banco.py test_regear_marcas_real.py
"""
import json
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
# A tabela das marcas é do site (db.init_db de lá); aqui, a mesma estrutura.
q('''CREATE TABLE IF NOT EXISTS regear_compra_marca (
     item_id INTEGER NOT NULL, idx INTEGER NOT NULL, unidade INTEGER NOT NULL,
     marcado_por TEXT DEFAULT '', marcado_em TIMESTAMP DEFAULT NOW(),
     PRIMARY KEY (item_id, idx, unidade))''')
q("DELETE FROM regear_pedidos WHERE channel_id LIKE '9200%%'")

pid = R.criar_pedido('920001', '1', 'Fulano')
q("UPDATE regear_pedidos SET status='aprovado' WHERE id=%s", (pid,))
compra = [{'item_id': 'T8_MAIN_SWORD', 'nome': 'Espada', 'tier': '8.0', 'qtd': 1},
          {'nome': 'Elmo X / Bota Y', 'tier': '8.0', 'qtd': 1},
          {'item_id': 'T8_OFF_SHIELD', 'nome': 'Escudo', 'tier': '8.0', 'qtd': 1}]
item = q("INSERT INTO regear_itens (pedido_id, tipo, titulo, tier, compra_json) VALUES (%s, 'build', 'x', 8, %s) "
         "RETURNING id", (pid, json.dumps(compra)), 'one')[0]
q("INSERT INTO regear_compra_marca (item_id, idx, unidade, marcado_por) VALUES (%s, 0, 0, 'Comprador'), "
  "(%s, 2, 0, 'Comprador')", (item, item))

# O catálogo acha as duas peças da digitada (o catálogo de nomes é do site e não
# existe neste banco: os nomes ficam como vieram).
def dividir(x, buscar):
    return [dict(x, item_id='T8_HEAD_X', nome='Elmo X', digitado=True),
            dict(x, item_id='T8_SHOES_Y', nome='Bota Y', digitado=True)]


R.resolver_entrada = dividir
R.nomes_pt = lambda ids: {}
R.resolver_digitados()
nova = json.loads(q('SELECT compra_json FROM regear_itens WHERE id=%s', (item,), 'one')[0])
checar([x.get('item_id') for x in nova] == ['T8_MAIN_SWORD', 'T8_HEAD_X', 'T8_SHOES_Y', 'T8_OFF_SHIELD'],
       f'a digitada virou duas peças ({[x.get("item_id") for x in nova]})')
marcas = {(i, k) for i, k in q('SELECT idx, unidade FROM regear_compra_marca WHERE item_id=%s', (item,), 'all')}
checar(marcas == {(0, 0), (3, 0)}, f'a marca do escudo foi junto para a posição nova ({sorted(marcas)})')

# BUG-R9 (revisão de dezembro): a staff salva no site enquanto o bot procura no
# catálogo. Antes, o bot gravava por cima a lista que tinha lido antes — a edição
# do site sumia — e remapeava a marca a partir da lista velha.
escudo = {'item_id': 'T8_OFF_SHIELD', 'nome': 'Escudo', 'tier': '8.0', 'qtd': 1}
item3 = q("INSERT INTO regear_itens (pedido_id, tipo, titulo, tier, compra_json) VALUES (%s, 'build', 'z', 8, %s) "
          "RETURNING id", (pid, json.dumps([{'nome': 'Elmo X / Bota Y', 'tier': '8.0', 'qtd': 1}, escudo])), 'one')[0]
q("INSERT INTO regear_compra_marca (item_id, idx, unidade, marcado_por) VALUES (%s, 1, 0, 'Comprador')", (item3,))


def site_salva_no_meio(x, buscar):
    # A staff tirou a digitada no site, e o site levou a marca do escudo para a posição 0.
    q('UPDATE regear_itens SET compra_json=%s WHERE id=%s', (json.dumps([escudo]), item3))
    q('UPDATE regear_compra_marca SET idx=0 WHERE item_id=%s AND idx=1', (item3,))
    return dividir(x, buscar)


R.resolver_entrada = site_salva_no_meio
R.resolver_digitados()
R.resolver_entrada = dividir
agora = json.loads(q('SELECT compra_json FROM regear_itens WHERE id=%s', (item3,), 'one')[0])
checar(agora == [escudo], f'a edição feita no site durante a busca fica; o bot não grava por cima '
                          f'({[x.get("item_id") for x in agora]})')
marcas3 = {(i, k) for i, k in q('SELECT idx, unidade FROM regear_compra_marca WHERE item_id=%s', (item3,), 'all')}
checar(marcas3 == {(0, 0)}, f'e a marca do escudo fica onde o site pôs ({sorted(marcas3)})')

# Sem a tabela das marcas (site ainda não subiu), o bot continua resolvendo.
q('DROP TABLE regear_compra_marca')
item2 = q("INSERT INTO regear_itens (pedido_id, tipo, titulo, tier, compra_json) VALUES (%s, 'build', 'y', 8, %s) "
          "RETURNING id", (pid, json.dumps([{'nome': 'Elmo X / Bota Y', 'tier': '8.0', 'qtd': 1}])), 'one')[0]
try:
    R.resolver_digitados()
    nova2 = json.loads(q('SELECT compra_json FROM regear_itens WHERE id=%s', (item2,), 'one')[0])
    checar(len(nova2) == 2, 'sem a tabela das marcas: resolve do mesmo jeito')
except Exception as e:
    checar(False, f'sem a tabela das marcas: não pode quebrar ({e!r})')

q("DELETE FROM regear_itens WHERE pedido_id=%s", (pid,))
q("DELETE FROM regear_pedidos WHERE id=%s", (pid,))
print()
if falhas:
    print(f'{len(falhas)} falha(s)')
    sys.exit(1)
print('OK: a marca de compra vai junto com a peça')
