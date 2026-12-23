"""Nome que serve para mais de um item não escolhe sozinho (BUG-R2, revisão de 12/2026).

Antes, "Maça" virava a Maça do Ancião (a comum), e não a de Íncubo, a Pesada ou a
Pétrea; a compra saía errada e a conferência na API procurava a arma errada.
Agora: nome exato (com o título do tier, "Maça do Ancião") escolhe; nome que só
começa igual a 2 ou mais itens fica para alguém escolher. Roda o escolher_item e
o _buscar_no_catalogo de verdade, com a busca do catálogo trocada por uma lista.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))

import market  # noqa: E402
import regear as R  # noqa: E402

falhas = []


def conferir(nome, cond, extra=''):
    print(('  ok    ' if cond else '  FALHA ') + nome + (f' ({extra})' if not cond and extra != '' else ''))
    if not cond:
        falhas.append(nome)


MACAS = [('T8_MAIN_MACE', 'Maça do Ancião'), ('T8_MAIN_MACE_HELL', 'Maça de Íncubo do Ancião'),
         ('T8_2H_MACE', 'Maça Pesada do Ancião'), ('T8_MAIN_ROCKMACE_KEEPER', 'Maça Pétrea do Ancião'),
         ('T7_MAIN_MACE', 'Maça do Grão-mestre'), ('T7_MAIN_MACE_HELL', 'Maça de Íncubo do Grão-mestre')]

r = R.escolher_item('Maça', MACAS)
conferir('"Maça" sozinha: ambíguo', r[0] == 'ambiguo', r)
conferir('e mostra as opções (uma por item)', r[0] == 'ambiguo' and 'Maça de Íncubo do Ancião' in r[1]
         and len(r[1]) == 4, r)
conferir('"Maça de Íncubo": escolhe a de Íncubo',
         R.escolher_item('Maça de Íncubo', MACAS) == ('ok', 'T8_MAIN_MACE_HELL'))
conferir('"maca de incubo" (sem acento): também', R.escolher_item('maca de incubo', MACAS)[1] == 'T8_MAIN_MACE_HELL')
conferir('"Maça do Ancião" (o nome exato da comum): escolhe a comum',
         R.escolher_item('Maça do Ancião', MACAS) == ('ok', 'T8_MAIN_MACE'))
conferir('"Maça do Grão-mestre" (exato, outro tier): a comum',
         R.escolher_item('Maça do Grão-mestre', MACAS) == ('ok', 'T7_MAIN_MACE'))
conferir('um item só (vários tiers): escolhe', R.escolher_item('Íncubo', MACAS[1:2] + MACAS[5:6])[0] == 'ok')
conferir('código do item (T8_MAIN_MACE_HELL): escolhe',
         R.escolher_item('T8_MAIN_MACE_HELL', MACAS) == ('ok', 'T8_MAIN_MACE_HELL'))
conferir('nada achado: nada', R.escolher_item('xyz', []) == ('nada', None))
conferir('"Quebra Reino" acha "Quebra-reino" (hífen)',
         R.escolher_item('Quebra Reino', [('T8_2H_HAMMER_UNDEAD', 'Quebra-reino do Ancião')])[0] == 'ok')
botas = [('T7_SHOES_PLATE_SET1', 'Botas de Soldado do Grão-mestre')]
conferir('"Bota de Soldado" (singular) acha as botas', R.escolher_item('Bota de Soldado', botas)[0] == 'ok')

# A busca automática das peças digitadas (resolver_digitados) usa a mesma regra.
orig = market._search_items
respostas = {'Maça': MACAS, 'Maça de Íncubo': MACAS[1:2] + MACAS[5:6],
             'cajado enraizado': [('T8_2H_NATURESTAFF_KEEPER', 'Cajado Enraizado do Ancião')]}
market._search_items = lambda texto, n=10: respostas.get(texto, [])
conferir('digitada "Maça": fica digitada para a staff escolher', R._buscar_no_catalogo('Maça') is None)
conferir('digitada "Maça de Íncubo": acha', R._buscar_no_catalogo('Maça de Íncubo') == 'T8_MAIN_MACE_HELL')
conferir('apelido "arvore" continua achando o Enraizado',
         R._buscar_no_catalogo('arvore') == 'T8_2H_NATURESTAFF_KEEPER')
market._search_items = orig

print()
if falhas:
    print(f'{len(falhas)} falha(s)')
    sys.exit(1)
print('OK: nome ambíguo não escolhe sozinho')
