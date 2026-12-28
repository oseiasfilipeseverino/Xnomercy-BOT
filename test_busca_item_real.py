"""/preco com a sugestão escolhida na lista, em Postgres de verdade (22/12/2026).

Quem escolhe uma sugestão manda o código do item (T4_BAG), e não o nome. A busca apagava o "_" e
procurava T4BAG: nunca achava, e a pessoa lia "escolha uma sugestão da lista", que é o que ela
tinha acabado de fazer. Estava assim desde 08/07.

28/12 (V3-18): "8.3" e "bolsa 6" são tier e encantamento, e nome em inglês também acha.

A busca, as sugestões e o comando são os de verdade; só o Discord e o catálogo são de mentira.
Só roda pela testes_banco.py (Postgres descartável).
Uso:  python testes_banco.py test_busca_item_real.py
"""
import asyncio
import os
import sys
import types
from urllib.parse import urlparse

if not os.environ.get('XNM_BANCO_DESCARTAVEL'):
    print('  (fora da testes_banco.py: pulado)')
    sys.exit(0)
assert urlparse(os.environ['DATABASE_URL']).hostname in ('127.0.0.1', 'localhost', '::1', 'postgres'), 'banco não é local'

falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import database as D  # noqa: E402
import market  # noqa: E402
import regear  # noqa: E402

INGLES = {'BAG': "Elder's Bag", '2H_CROSSBOW': "Elder's Crossbow", '2H_CROSSBOWLARGE': "Elder's Heavy Crossbow"}
# "Sacola" é mais curto que "Bolsa do Adepto" de propósito: sem a regra do código exato, a busca
# por T4_BAG daria T4_BAG_INSIGHT, porque o empate vai para o nome mais curto.
CATALOGO = [
    ('T4_BAG', 'Bolsa do Adepto', 4), ('T4_BAG@1', 'Bolsa do Adepto', 4), ('T4_BAG_INSIGHT', 'Sacola', 4),
    ('T8_BAG', 'Bolsa do Ancião', 8), ('T8_BAG@2', 'Bolsa do Ancião', 8),
    ('T8_2H_CROSSBOW', 'Besta do Ancião', 8), ('T8_2H_CROSSBOW@1', 'Besta do Ancião', 8),
    ('T8_2H_CROSSBOWLARGE', 'Besta Pesada do Ancião', 8), ('T8_2H_CROSSBOWLARGE@1', 'Besta Pesada do Ancião', 8),
    ('T5_2H_CROSSBOW', 'Besta do Perito', 5),
    ('X1', 'xa%b', 1), ('X2', 'xa_b', 1), ('X3', 'xa\\b', 1), ('X4', 'xazb', 1),
]


def sql(q, *a):
    c = D.get_connection()
    try:
        k = c.cursor()
        k.execute(q, a)
        linhas = k.fetchall() if k.description else []
        c.commit()
        return linhas
    finally:
        D.release(c)


def tirar_tudo():
    sql('DROP TABLE IF EXISTS items_catalog')
    for uid, _, _ in CATALOGO:
        sql('DELETE FROM prices_cache WHERE item_id=%s', uid)


def preparar():
    """O catálogo e a extensão unaccent são do site. O Postgres deste PC não tem a extensão, e aí
    vale uma função com o mesmo nome; o do CI tem."""
    tirar_tudo()
    try:
        sql('CREATE EXTENSION IF NOT EXISTS unaccent')
    except Exception:
        com, sem = 'áàâãéêíóôõúç', 'aaaaeeiooouc'
        sql('CREATE OR REPLACE FUNCTION unaccent(text) RETURNS text LANGUAGE sql IMMUTABLE AS '
            f"$$ SELECT translate($1, '{com + com.upper()}', '{sem + sem.upper()}') $$")
    sql("CREATE TABLE items_catalog (unique_name TEXT PRIMARY KEY, name_pt TEXT DEFAULT '', name_en TEXT DEFAULT '', "
        'tier INTEGER DEFAULT 0)')
    for i, (uid, nome, tier) in enumerate(CATALOGO, 1):
        sql('INSERT INTO items_catalog (unique_name, name_pt, name_en, tier) VALUES (%s,%s,%s,%s)', uid, nome,
            INGLES.get(uid.split('@')[0][3:], uid), tier)
        sql("INSERT INTO prices_cache (item_id, city, quality, sell_min) VALUES (%s,'Caerleon',1,%s)", uid, i * 1000)


def achar(texto, limite=20):
    """Os códigos achados, na ordem. None se o banco recusou a busca."""
    r = market._search_items(texto, limite)
    return None if r is None else [x[0] for x in r]


class Interacao:
    """Guarda o que a pessoa lê: textos e embeds."""

    def __init__(self):
        self.user = types.SimpleNamespace(id=941)
        self.response = self.followup = self
        self.textos, self.embeds = [], []

    def is_done(self):
        return True

    async def defer(self, **k):
        pass

    async def delete_original_response(self):
        pass

    async def send(self, content=None, *, embed=None, **k):
        if embed is not None:
            self.embeds.append(embed)
        else:
            self.textos.append(content)


async def comandos():
    cog = market.MarketCog(None)
    lista = await market.MarketCog._item_autocomplete(cog, Interacao(), 'bolsa')
    checar([c.value for c in lista] == ['T8_BAG', 'T4_BAG'], f'"bolsa" sugere as duas ({[c.value for c in lista]})')
    lista81 = await market.MarketCog._item_autocomplete(cog, Interacao(), 'besta 8.1')
    checar([(c.value, c.name) for c in lista81] == [('T8_2H_CROSSBOW@1', 'Besta do Ancião (T8.1)'), ('T8_2H_CROSSBOWLARGE@1', 'Besta Pesada do Ancião (T8.1)')],
           f'"besta 8.1" sugere as encantadas, dizendo o encantamento ({[c.name for c in lista81]})')
    # Uma sugestão de cada item, e um código encantado digitado à mão.
    for uid, nome in [(c.value, c.name) for c in lista] + [('T8_2H_CROSSBOW@1', 'Besta do Ancião (T8.1)')]:
        it = Interacao()
        await market.MarketCog.preco.callback(cog, it, uid)
        lido = [(e.title, e.description.split('`')[1]) for e in it.embeds]
        checar(lido == [(nome, uid)], f'/preco com {uid}: mostra o próprio item ({lido or it.textos})')
    it = Interacao()
    await market.MarketCog.preco.callback(cog, it, 'T9_NAO_EXISTE')
    checar(not it.embeds and it.textos == [market.NENHUM_ITEM.format('T9_NAO_EXISTE')], 'código que não existe continua sem achar')


preparar()
try:
    print('\n-- código do item (é o que a sugestão da lista manda)')
    checar(achar('T4_BAG', 1) == ['T4_BAG'], f'T4_BAG traz T4_BAG, e não o encantado nem o INSIGHT ({achar("T4_BAG", 1)})')
    checar(achar('t4_bag', 1) == ['T4_BAG'], f'em minúsculas também ({achar("t4_bag", 1)})')
    checar(achar('T4_BAG') == ['T4_BAG', 'T4_BAG_INSIGHT', 'T4_BAG@1'], f'e os parecidos vêm depois ({achar("T4_BAG")})')
    checar(achar('T8_2H_CROSSBOW@1', 1) == ['T8_2H_CROSSBOW@1'], f'encantado traz o encantado ({achar("T8_2H_CROSSBOW@1", 1)})')
    checar(regear._buscar_no_catalogo('T8_2H_CROSSBOW') == 'T8_2H_CROSSBOW',
           f'e a peça do regear digitada pelo código também acha ({regear._buscar_no_catalogo("T8_2H_CROSSBOW")})')

    print('\n-- nome do item: como antes')
    bestas = ['T8_2H_CROSSBOW', 'T8_2H_CROSSBOWLARGE', 'T8_2H_CROSSBOW@1', 'T8_2H_CROSSBOWLARGE@1', 'T5_2H_CROSSBOW']
    for texto, esperado in (('besta', bestas), ('  Besta ', bestas), ('besta ancião', bestas[:4]), ('anciao besta', bestas[:4]),
                            ('Besta do Ancião', ['T8_2H_CROSSBOW', 'T8_2H_CROSSBOW@1', 'T8_2H_CROSSBOWLARGE', 'T8_2H_CROSSBOWLARGE@1']),
                            ('besta do anciao', ['T8_2H_CROSSBOW', 'T8_2H_CROSSBOW@1', 'T8_2H_CROSSBOWLARGE', 'T8_2H_CROSSBOWLARGE@1']),
                            ('T8 bag', ['T8_BAG', 'T8_BAG@2']), ('espada', []), ('b', []), ('', [])):
        checar(achar(texto) == esperado, f'{texto!r}: {achar(texto)}')

    print('\n-- tier e encantamento escritos junto')
    for texto, esperado in (('besta 8.1', ['T8_2H_CROSSBOW@1', 'T8_2H_CROSSBOWLARGE@1']), ('8.1 besta', ['T8_2H_CROSSBOW@1', 'T8_2H_CROSSBOWLARGE@1']),
                            ('Besta do Ancião T8.1', ['T8_2H_CROSSBOW@1', 'T8_2H_CROSSBOWLARGE@1']), ('besta 8@1', ['T8_2H_CROSSBOW@1', 'T8_2H_CROSSBOWLARGE@1']),
                            ('besta 8.0', bestas[:2]), ('besta 5', bestas[4:]), ('t5 besta', bestas[4:]), ('bolsa 4', ['T4_BAG', 'T4_BAG@1']),
                            ('bolsa 6', []), ('besta 8.3', []), ('8.1', []), ('8', []), ('t8', [])):
        checar(achar(texto) == esperado, f'{texto!r}: {achar(texto)}')
    for texto, esperado in (('Besta do Ancião 8.1', 'T8_2H_CROSSBOW@1'), ('Besta Pesada do Ancião', 'T8_2H_CROSSBOWLARGE'), ('besta 8.1', None)):
        checar(regear._buscar_no_catalogo(texto) == esperado, f'peça do regear {texto!r}: {regear._buscar_no_catalogo(texto)}')
    print('\n-- nome em inglês')
    for texto, esperado in (('heavy crossbow', ['T8_2H_CROSSBOWLARGE', 'T8_2H_CROSSBOWLARGE@1']), ('heavy crossbow 8.1', ['T8_2H_CROSSBOWLARGE@1'])):
        checar(achar(texto) == esperado, f'{texto!r}: {achar(texto)}')

    print('\n-- %, _ e \\ valem como letra')
    for texto in ('%%', '__', '%_', '\\\\', 'bolsa\\', '%%%%%%'):
        checar(achar(texto) == [], f'{texto!r} não traz o catálogo ({achar(texto)})')
    for texto, uid in (('a%b', 'X1'), ('a_b', 'X2'), ('a\\b', 'X3'), ('azb', 'X4')):
        checar(achar(texto) == [uid], f'{texto!r} só acha quem tem isso no nome ({achar(texto)})')

    print('\n-- o comando')
    asyncio.run(comandos())
finally:
    tirar_tudo()

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: a sugestão escolhida na lista acha o próprio item')
