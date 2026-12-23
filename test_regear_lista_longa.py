"""Lista de compras e pedido grandes demais para o Discord (BUG-R6).

Antes, o texto era cortado em 4.000 caracteres no meio de uma linha, sem dizer
quanto faltou, e o bloco "Digitados", que vem por último, sumia. Agora corta em
linha inteira e a última linha diz quantos itens ficaram de fora (e quantos
digitados), mandando para o site. No pedido, o total estimado nunca some.
Roda o embed_lista e o montar_embed de verdade.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))

import regear as R  # noqa: E402

falhas = []


def conferir(nome, cond, extra=''):
    print(('  ok    ' if cond else '  FALHA ') + nome + (f' ({extra})' if not cond and extra != '' else ''))
    if not cond:
        falhas.append(nome)


def item(i):
    return {'qtd': 2, 'nome': f'Peça de teste número {i:02d} com um nome bem comprido', 'tier': '8.0',
            'item_id': f'T8_TESTE_{i}', 'quem': ['Fulano']}


digitado = {'qtd': 1, 'nome': 'Espada digitada', 'tier': '8.0', 'item_id': None, 'quem': ['Beltrano']}

# Lista curta: igual a antes, sem aviso.
curta = R.embed_lista([item(1), item(2), digitado]).description
conferir('lista curta: sem aviso de corte', 'e mais' not in curta and 'Espada digitada' in curta, curta)

# 80 itens e 1 digitado: não cabe.
desc = R.embed_lista([item(i) for i in range(80)] + [digitado]).description
linhas = desc.splitlines()
conferir('cabe no limite do Discord', len(desc) <= 4000, len(desc))
mostrados = sum(1 for l in linhas if l.startswith('**') and 'Peça de teste' in l)
aviso = linhas[-1]
conferir('a última linha diz quantos ficaram de fora', f'mais {80 - mostrados} itens' in aviso, aviso)
conferir('e avisa que o digitado ficou de fora', '1 digitado' in aviso, aviso)
conferir('e manda para o site', 'site' in aviso, aviso)
originais = {f'**2** {item(i)["nome"]} **8.0**' for i in range(80)}
cortadas = [l for l in linhas if l.startswith('**2**') and l not in originais]
conferir('nenhuma linha cortada no meio', not cortadas, cortadas[:1])

# Pedido com muitas builds: o total estimado continua no fim.
compra = [{'qtd': 1, 'nome': f'Peça comprida de exemplo {k}', 'tier': '8.0', 'preco': 100000} for k in range(5)]
itens = [{'tipo': 'build', 'titulo': f'Build de teste {n}', 'tier': 8, 'enc': 0, 'qtd': 1, 'morte_info': '',
          'avisos': '', 'compra_json': json.dumps(compra), 'itens_json': '[]'} for n in range(30)]
pedido = {'id': 7, 'username': 'Fulano', 'status': 'enviado', 'motivo_recusa': '', 'aprovado_por': '',
          'pago_por': ''}
desc = R.montar_embed(pedido, itens).description
conferir('pedido grande cabe no limite', len(desc) <= 4000, len(desc))
conferir('o total estimado não some', 'Estimado:' in desc and '15.000.000' in desc, desc[-200:])
conferir('o pedido diz que ficou coisa de fora', 'e mais' in desc and 'site' in desc, desc[-300:])

print()
if falhas:
    print(f'{len(falhas)} falha(s)')
    sys.exit(1)
print('OK: lista e pedido grandes cortam em linha inteira e dizem o que faltou')
