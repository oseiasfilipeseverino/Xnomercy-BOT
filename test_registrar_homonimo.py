"""/registrar com nome repetido no Albion escolhe o personagem da XnoMercy.

17/10/2026: "Ferrugem" (nome trocado) tem 5 personagens no Albion (so muda
maiuscula); so o "FERRUGEM" esta na guild. O bot pegou o primeiro (sem guild) e
registrou um membro como "Sem guild". Executa _search_player com a API de mentira,
devolvendo na mesma ordem o que a API devolveu nesse dia.
Uso:  python test_registrar_homonimo.py
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
falhas = []


def checar(cond, label):
    if not cond:
        falhas.append(label)
    print(f'  {"ok  " if cond else "FALHA"}  {label}')


import albion_register as R

RESPOSTA = [   # a ordem da busca de 17/10/2026, com nomes, ids e fama inventados
    {'Name': 'Ferrugem', 'GuildName': '', 'Id': 'sem1', 'KillFame': 5000000},
    {'Name': 'FERRUGEM', 'GuildName': 'XNoMercy', 'Id': 'nosso', 'KillFame': 400000},
    {'Name': 'FERRUGEM', 'GuildName': '', 'Id': 'sem2', 'KillFame': 0},
    {'Name': 'Ferrugem', 'GuildName': '', 'Id': 'sem3', 'KillFame': 0},
    {'Name': 'Ferrugem', 'GuildName': 'Outra Guild', 'Id': 'outra', 'KillFame': 1500000},
    {'Name': 'ferrugemxx', 'GuildName': '', 'Id': 'parecido', 'KillFame': 0},
]


class Resp:
    ok = True
    status_code = 200

    def __init__(self, players):
        self._p = players

    def json(self):
        return {'players': self._p}


R.requests.get = lambda url, **kw: Resp(RESPOSTA)
R.time.sleep = lambda s: None

p = R._search_player('Ferrugem')
checar(p and p['Id'] == 'nosso' and p['GuildName'] == 'XNoMercy',
       f'escolhe o FERRUGEM da XnoMercy, nao o 1o da lista ({p and p["Id"]})')
checar(R._in_guild(p)[0], 'o registro sai como membro da guild')

fora = [x for x in RESPOSTA if x['GuildName'] != 'XNoMercy']
R.requests.get = lambda url, **kw: Resp(fora)
p = R._search_player('Ferrugem')
checar(p and p['Id'] == 'outra', f'ninguem na XnoMercy: mesma grafia e com guild ({p and p["Id"]})')

R.requests.get = lambda url, **kw: Resp([{'Name': 'Outro', 'GuildName': 'X', 'Id': '1'}])
checar(R._search_player('Ferrugem') is False, 'nome que nao existe continua "nao encontrado"')

if falhas:
    print(f'\nFALHOU: {len(falhas)}')
    sys.exit(1)
print('\nOK: registro com nome repetido no Albion')
