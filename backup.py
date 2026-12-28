"""
backup.py — cópia diária do banco, postada num canal que só a liderança vê.

Existe porque em 30/09 o banco estava SEM backup nenhum: o volume do Postgres
no Railway não tinha agendamento, e a única cópia (manual, de 23/08) tinha
vencido em 22/09. Saldo, extrato, eventos, splits e energia da guild inteira
estavam num disco só, sem volta se corrompesse ou se alguém apagasse algo.

A cópia vai pro Discord de propósito: fica FORA do Railway, então serve até se
o problema for a própria conta/projeto de lá. Leva só o que não se reconstrói;
preços, catálogo e receitas o sistema baixa de novo sozinho. Para restaurar:
restaurar_backup.py.

- Todo dia às 04:00 (Brasília), e na hora com /backup_agora (financeiro).
- Um snapshot só (REPEATABLE READ): as tabelas batem entre si, mesmo com o bot
  gravando durante a leitura.
- Só posta num canal que ninguém fora da staff enxergue (canal_privado).
"""
import datetime
import gzip
import io
import json
import sys
import types

import discord
from discord import app_commands
from discord.ext import commands, tasks

import database
from discord_utils import SEM_MENCOES, alertar_financeiro, sem_derrubar
from permissions import SO_LIDERANCA, is_financial

FORMATO = 'xnomercy-backup-1'
FALHOU = ('A cópia do banco não saiu. Rode `/backup_agora` de novo daqui a alguns minutos; se continuar, '
          'avise quem cuida do bot. O erro técnico está no log do bot.')

# O que NÃO dá pra reconstruir. Toda tabela que o bot ou o site criam fica numa
# destas duas listas: o test_backup confere, e a cópia diária avisa se achar no
# banco uma tabela que não está em nenhuma. Até 20/12/2026 a lista era só esta
# primeira parte, e a cópia não levava regear nem advertências (BUG-E1).
TABELAS = [
    'players', 'transactions', 'member_departures',
    'scheduled_events', 'slot_assignments', 'pending_splits',
    'events', 'event_participants', 'event_templates',
    'energy_records', 'tickets', 'ticket_messages',
    'builds', 'purge_strikes',
    'guild_config', 'site_config', 'site_sections', 'welcome_config',
    'permissions', 'app_users',
    'advertencias', 'advertencia_fila',
    'regear_pedidos', 'regear_itens', 'regear_compra_marca',
    'regear_historico',   # criada pelo site (BUG-R5, revisão de dezembro)
    'registro_fila',
    'evento_imagem',      # qual imagem de comp cada evento usa (site, 23/12/2026)
    'evento_edicoes',     # o que mudou num evento já postado (site, 28/12/2026)
    'chamadas',           # quem foi a cada CTA, e quem conferiu as faltas (28/12/2026)
]

# Fora de propósito. Preço, catálogo e receitas: o price_updater e o site baixam
# de novo sozinhos. Passageiras: cache de API, contagem de acesso, logs na fila e
# a vigia (o "estou vivo" do bot, regravado a cada minuto; na cópia, a linha que
# o bot cria ao ligar faria a restauração recusar).
FORA = (
    'prices_cache', 'prices_scan', 'price_demand', 'items_catalog', 'item_recipes',
    'api_cache', 'rate_hits', 'pending_logs', 'vigia',
    # Imagens das comps (PNG de centenas de KB cada): estourariam o limite do
    # arquivo da cópia. Os originais ficam no PC do Oseias e dá pra subir de novo.
    'comp_imagens',
    # Parada desde agosto: nenhum código cria nem usa. Enquanto ia na cópia, a
    # restauração num banco novo parava nela sem gravar nada (V3-02).
    'albion_guild_members',
    # Do /alerta_preco, que saiu em 28/12/2026 sem ninguém nunca ter criado um.
    'price_alerts',
)

# Hash de senha não vai pra arquivo postado no Discord, nem criptografado. Numa
# restauração, quem tem login de usuário/senha no site cria a senha de novo.
OMITIR = {'app_users': {'password_hash'}}

# Quem pode enxergar o canal da cópia. Era o contrário, uma lista de proibidos, e um
# cargo novo com outro nome passava (SEG-19, revisão de 12/2026).
CARGOS_DA_STAFF = ('Líder', 'Vice Líder', 'Officer', 'Sub Officer', 'Staff')
# Estes nunca podem, nem com permissão de administrador ou do Financeiro.
CARGOS_PROIBIDOS = ('Membro', 'Amigo', 'Forasteiro')

# 07:00 UTC = 04:00 em Brasília: madrugada, ninguém mexendo em split.
HORARIO = datetime.time(hour=7, minute=0, tzinfo=datetime.timezone.utc)

LIMITE_ARQUIVO = 7_500_000   # abaixo dos 8 MB que qualquer servidor aceita


def gerar_backup():
    """(conteúdo .json.gz, resumo). Só leitura. Roda via run_db."""
    conn = database.get_connection()
    try:
        # get_connection pode ter aberto transação ao testar a conexão (SELECT 1), e
        # SET TRANSACTION só vale como primeiro comando dela.
        conn.rollback()
        c = conn.cursor()
        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        tabelas = {}
        for t in TABELAS:
            c.execute('SELECT to_regclass(%s) IS NOT NULL', ('public.' + t,))
            if not c.fetchone()[0]:
                continue          # tabela que só existe numa instalação nova
            c.execute(f'SELECT * FROM {t}')
            colunas = [d[0] for d in c.description]
            fora = OMITIR.get(t, set())
            manter = [i for i, col in enumerate(colunas) if col not in fora]
            tabelas[t] = {'colunas': [colunas[i] for i in manter],
                          'linhas': [[r[i] for i in manter] for r in c.fetchall()]}
        c.execute('SELECT COALESCE(SUM(balance), 0) FROM players')
        saldo_total = float(c.fetchone()[0] or 0)
        c.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        sem_copia = sorted({r[0] for r in c.fetchall()} - set(TABELAS) - set(FORA))
        conn.rollback()
    finally:
        database.release(conn)

    doc = {'formato': FORMATO,
           'gerado_em': datetime.datetime.now(datetime.timezone.utc).isoformat(),
           'tabelas': tabelas}
    bruto = json.dumps(doc, ensure_ascii=False, default=str).encode('utf-8')
    resumo = {'linhas': {t: len(v['linhas']) for t, v in tabelas.items()},
              'saldo_total': saldo_total,
              'sem_copia': sem_copia,
              'bytes': 0}
    conteudo = gzip.compress(bruto, 9)
    resumo['bytes'] = len(conteudo)
    return conteudo, resumo


def _pode_ver_a_copia(cargo):
    if cargo.name in CARGOS_PROIBIDOS:
        return False
    # Quem tem o Financeiro já gera a cópia com /backup_agora. Administrador enxerga todo
    # canal, e não há como fechar para ele. Cargo de bot não dá para pôr numa pessoa.
    return (cargo.name in CARGOS_DA_STAFF or cargo.permissions.administrator or cargo.is_bot_managed()
            or is_financial(types.SimpleNamespace(roles=[cargo])))


def canal_privado(guild, canal):
    """'' se só a staff enxerga o canal; senão, o motivo de NÃO ser."""
    if canal is None:
        return 'canal não encontrado'
    if canal.permissions_for(guild.default_role).view_channel:
        return f'#{canal.name} é visível para {guild.default_role.name}'
    veem = [r.name for r in guild.roles if canal.permissions_for(r).view_channel and not _pode_ver_a_copia(r)]
    if not veem:
        return ''
    resto = f' e mais {len(veem) - 5}' if len(veem) > 5 else ''
    return f'#{canal.name} é visível para {", ".join(veem[:5])}{resto}'


class BackupCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.backup_diario.start()

    def cog_unload(self):
        self.backup_diario.cancel()

    def _get_guild(self):
        import config
        return config.get_home_guild(self.bot)

    async def _canal(self, guild):
        cid = (await database.run_db(database.get_config, 'channel_backup')
               or await database.run_db(database.get_config, 'channel_financeiro'))
        return guild.get_channel(int(cid)) if cid else None

    async def fazer_backup(self, guild):
        """Gera e posta. (ok, texto pra quem pediu)."""
        canal = await self._canal(guild)
        motivo = canal_privado(guild, canal)
        if motivo:
            print(f'[backup] NAO postado: {motivo}')
            como = 'Escolha um canal só da staff com `/configurar_canal` (Cópia do banco).'
            if canal:
                como = ('A cópia tem o saldo e o extrato de todo mundo: só a staff pode ver o canal. Tire esse '
                        'acesso nas permissões do canal, ou escolha outro com `/configurar_canal` (Cópia do banco).')
            await alertar_financeiro(guild, 'Cópia do banco não foi postada', f'Motivo: {motivo}. {como}')
            return False, f'Não postei: {motivo}. {como}'

        conteudo, resumo = await database.run_db(gerar_backup)
        if resumo['bytes'] > LIMITE_ARQUIVO:
            msg = (f'A cópia ficou com {resumo["bytes"] / 1e6:.1f} MB, acima do que o Discord aceita, e não foi '
                   'postada. Avise quem cuida do bot: é preciso dividir o arquivo.')
            print(f'[backup] {msg}')
            await alertar_financeiro(guild, 'Cópia do banco grande demais', msg)
            return False, msg

        agora = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3)))
        nome = f'xnomercy-backup-{agora:%Y-%m-%d-%H%M}.json.gz'
        n = resumo['linhas']
        texto = (f'🗄️ **Cópia do banco — {agora:%d/%m/%Y %H:%M}**\n'
                 f'{n.get("players", 0)} players (saldo total '
                 f'{resumo["saldo_total"]:,.0f} prata) · {n.get("transactions", 0)} transações · '
                 f'{n.get("scheduled_events", 0)} eventos · {n.get("pending_splits", 0)} splits · '
                 f'{n.get("energy_records", 0)} registros de energia · '
                 f'{n.get("regear_pedidos", 0)} pedidos de regear · '
                 f'{n.get("advertencias", 0)} advertências · '
                 f'{resumo["bytes"] / 1024:.0f} KB\n')
        if resumo.get('sem_copia'):
            texto += ('⚠️ Estas tabelas do banco não estão na cópia nem na lista do que fica de fora: '
                      + ', '.join(resumo['sem_copia'])
                      + '. Avise quem cuida do bot para decidir em qual lista do backup.py elas entram.\n')
        texto += ('-# Guarde este arquivo: sem ele não há como recuperar saldos. '
                  'Restaurar: `restaurar_backup.py`.')
        await canal.send(texto, file=discord.File(io.BytesIO(conteudo), filename=nome),
                         allowed_mentions=SEM_MENCOES)
        print(f'[backup] postado em #{canal.name}: {resumo["bytes"]} bytes, {n}')
        with sem_derrubar('backup: anotar a hora'):
            await database.run_db(database.set_config, 'backup_ultimo', agora.isoformat())
        return True, f'Cópia postada em {canal.mention}.'

    @tasks.loop(time=HORARIO)
    async def backup_diario(self):
        # Exceção não tratada mata o tasks.loop pra sempre — e backup parado
        # em silêncio é exatamente o problema que este arquivo resolve.
        guild = self._get_guild()
        if not guild:
            return
        try:
            await self.fazer_backup(guild)
        except Exception as e:
            print(f'[backup] erro: {e!r}', file=sys.stderr)
            await alertar_financeiro(guild, 'Cópia diária do banco falhou', FALHOU)

    @backup_diario.before_loop
    async def antes_do_backup(self):
        """Ao ligar: se a última cópia tem mais de 24 h, faz uma agora. O bot estava fora às 4h,
        ou a cópia falhou, e o dia ficava sem cópia sem ninguém saber (V3-17)."""
        await self.bot.wait_until_ready()
        with sem_derrubar('backup: cópia atrasada'):
            ultima = await database.run_db(database.get_config, 'backup_ultimo', True)
            um_dia = datetime.timedelta(hours=24)
            if ultima and datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(ultima) < um_dia:
                return
            await self.backup_diario()

    @app_commands.command(name='backup_agora',
                          description='[FINANCEIRO] Gera a cópia do banco agora e posta no canal privado.')
    async def backup_agora(self, interaction: discord.Interaction):
        if not is_financial(interaction.user):
            await interaction.response.send_message(SO_LIDERANCA, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            ok, texto = await self.fazer_backup(interaction.guild)
        except Exception as e:
            print(f'[backup] erro no /backup_agora: {e!r}', file=sys.stderr)
            ok, texto = False, FALHOU
        await interaction.followup.send(('✅ ' if ok else '⚠️ ') + texto, ephemeral=True)


async def setup(bot):
    await bot.add_cog(BackupCog(bot))
