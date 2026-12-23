"""Vínculo Discord -> personagem num Postgres de verdade (SEG-12, roda por testes_banco.py).

Quem é quem vinha do apelido do Discord, que muda e se repete. O registro passa a guardar
o vínculo. Sem DATABASE_URL, pula.  Uso:  python testes_banco.py test_vinculo_real.py
"""
import gzip
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))

if not os.environ.get('DATABASE_URL'):
    print('PULADO: sem DATABASE_URL')
    sys.exit(0)

import backup
import database as db

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


ANA, BIA, ANA_NOVA = 'TV900001', 'TV900002', 'TV900003'


def limpar():
    conn = db.get_connection()
    try:
        conn.cursor().execute("DELETE FROM guild_config WHERE key LIKE '%TV9%'")
        conn.commit()
    finally:
        db.release(conn)


def meus():
    return {k: v for k, v in db.personagens_vinculados().items() if k.startswith('TV9')}


db.init_db()
limpar()
try:
    print('\n-- o registro grava')
    db.vincular_personagem(ANA, 'AnaTeste')
    checar(meus() == {ANA: 'AnaTeste'}, f'uma conta, um personagem ({meus()})')
    db.vincular_personagem(ANA, 'AnaOutra')
    checar(meus() == {ANA: 'AnaOutra'}, f'registrar de novo troca o personagem ({meus()})')
    db.vincular_personagem(ANA_NOVA, 'anaoutra')
    checar(meus() == {ANA_NOVA: 'anaoutra'},
           f'mesmo personagem em conta nova: o último registro vale, a antiga perde ({meus()})')

    print('\n-- quem se registrou antes do vínculo existir')
    n = db.vincular_quem_falta([(BIA, 'BiaTeste'), (ANA_NOVA, 'Trocado'), (ANA, 'AnaOutra')])
    checar(n == 1, f'só grava quem falta ({n})')
    checar(meus() == {ANA_NOVA: 'anaoutra', BIA: 'BiaTeste'},
           f'não troca vínculo que já existe nem dá a alguém o personagem de outro ({meus()})')
    checar(db.vincular_quem_falta([(BIA, 'BiaTeste')]) == 0 and db.vincular_quem_falta([]) == 0,
           'repetir não grava nada')

    print('\n-- vai na cópia diária')
    doc = json.loads(gzip.decompress(backup.gerar_backup()[0]))
    linhas = doc['tabelas']['guild_config']['linhas']
    checar(any(BIA in str(l[0]) and l[1] == 'BiaTeste' for l in linhas), 'o vínculo está no arquivo do backup')
finally:
    limpar()

print()
if falhas:
    print(f'{len(falhas)} FALHA(S)')
    sys.exit(1)
print('tudo ok')
