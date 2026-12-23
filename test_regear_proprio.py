"""SEG-11 (revisão de 12/2026): staff de regear não aprova nem paga o próprio pedido.

O Líder fica de fora: ele já mexe em tudo da guild, então a trava não protegeria
nada e só atrapalharia. Roda o checar_acesso de verdade (o mesmo dos botões
Aprovar, Recusar e Pago), com membros falsos que têm cargos pelo nome, como no
Discord.
"""
import pathlib
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).parent))

import config  # noqa: E402
import regear as R  # noqa: E402

falhas = []


def conferir(nome, cond, extra=''):
    print(('  ok    ' if cond else '  FALHA ') + nome + (f' ({extra})' if not cond and extra != '' else ''))
    if not cond:
        falhas.append(nome)


# Quem tem o cargo Regear tem a permissão 'regear' (no bot, a lista vem do banco).
R.has_permission = lambda u, p: p == 'regear' and 'Regear' in {c.name for c in u.roles}


def membro(uid, *cargos):
    return types.SimpleNamespace(id=uid, roles=[types.SimpleNamespace(name=c) for c in cargos])


def pedido(status, dono='111'):
    return {'id': 5, 'discord_id': dono, 'status': status}


dono = membro(111, 'Regear')
outro = membro(222, 'Regear')
lider = membro(111, config.ROLES['lider'], 'Regear')

r = R.checar_acesso('aprovar', pedido('enviado'), dono)
conferir('staff não aprova o próprio pedido', r is not None and 'próprio' in r, r)
r = R.checar_acesso('pago', pedido('aprovado'), dono)
conferir('staff não marca como pago o próprio pedido', r is not None and 'próprio' in r, r)
conferir('outra pessoa da staff aprova', R.checar_acesso('aprovar', pedido('enviado'), outro) is None)
conferir('outra pessoa da staff marca como pago', R.checar_acesso('pago', pedido('aprovado'), outro) is None)
conferir('o Líder aprova o próprio pedido', R.checar_acesso('aprovar', pedido('enviado'), lider) is None)
conferir('o Líder marca o próprio como pago', R.checar_acesso('pago', pedido('aprovado'), lider) is None)
conferir('recusar o próprio continua valendo (não dá vantagem)',
         R.checar_acesso('recusar', pedido('enviado'), dono) is None)
conferir('o dono continua enviando o próprio pedido', R.checar_acesso('enviar', pedido('montando'), dono) is None)
r = R.checar_acesso('aprovar', pedido('enviado'), membro(333))
conferir('quem não é staff continua sem aprovar', r is not None and 'Regear' in r, r)

print()
if falhas:
    print(f'{len(falhas)} falha(s)')
    sys.exit(1)
print('OK: staff não aprova nem paga o próprio regear')
