"""核销已确认清仓会话的残留库存；默认只读预演，不补造历史成交。"""
import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def inspect_clear(conn, account, session_id, expected_volume):
    conn.row_factory = sqlite3.Row
    owners = {str(row[0]) for row in conn.execute(
        "SELECT DISTINCT account FROM trade_records WHERE COALESCE(account,'')!=''")}
    if owners != {str(account)}:
        raise ValueError("数据库账号不符或存在混合账号，拒绝核销")
    row = conn.execute("SELECT * FROM grid_trading_sessions WHERE id=?", (session_id,)).fetchone()
    if not row or row['status'] != 'stopped' or row['stop_reason'] != 'position_cleared':
        raise ValueError("仅处理已确认清仓的停止会话")
    code = row['stock_code'].split('.')[0]
    day = row['stop_time'][:10]
    if conn.execute("SELECT 1 FROM positions WHERE (stock_code=? OR stock_code LIKE ?) AND volume>0",
                    (code, code + '.%')).fetchone():
        raise ValueError("当前仍有持仓，拒绝核销")
    closed = conn.execute("""
        SELECT code,volume,source FROM position_snapshot
        WHERE account=? AND snapshot_date=? AND snapshot_type='close'
    """, (str(account), day)).fetchall()
    if not closed or any(r['source'] not in ('qmt_ipc', 'memory_db') for r in closed):
        raise ValueError("缺少清仓当日可信的收盘持仓快照")
    if any(r['source'] == 'memory_db' for r in closed):
        # memory_db 表示快照前已成功回源；再以同次实盘资产校验佐证。
        equity = conn.execute("""
            SELECT validation_status,source FROM account_equity_daily
            WHERE account=? AND date=? AND snapshot_type='close'
        """, (str(account), day)).fetchone()
        if not equity or equity['validation_status'] != 'valid' or equity['source'] != 'qmt_api':
            raise ValueError("持仓快照缺少同次有效实盘资产佐证")
    if any(str(r['code']).split('.')[0] == code and r['volume'] > 0 for r in closed):
        raise ValueError("收盘快照仍有该股持仓")
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    previous = (conn.execute("SELECT * FROM grid_inventory_exits WHERE session_id=?",
                            (session_id,)).fetchone() if 'grid_inventory_exits' in tables else None)
    volume = int(conn.execute("SELECT COALESCE(SUM(remaining_volume),0) FROM grid_lots WHERE session_id=?",
                              (session_id,)).fetchone()[0])
    if int(previous['volume'] if previous else volume) != expected_volume:
        raise ValueError("待核销数量与预期不符")
    return dict(session_id=session_id, stock_code=row['stock_code'],
                observed_at=row['stop_time'], before_open_volume=volume,
                exit_volume=expected_volume, already_applied=bool(previous),
                pnl_status='pending_external_reconciliation')


def repair(db_path, account, session_id, expected_volume, evidence, apply=False, backup_dir=None):
    if expected_volume <= 0 or not str(evidence or '').strip():
        raise ValueError("必须明确提供正数核销数量和清仓证据")
    path = Path(db_path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source:
        result = inspect_clear(source, account, session_id, expected_volume)
        result['applied'] = False
        if not apply or result['already_applied']:
            return result
        destination = Path(backup_dir) if backup_dir else path.parent / 'backup'
        destination.mkdir(parents=True, exist_ok=True)
        backup = destination / (path.name + '.before_external_exit_' +
                                datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.db')
        with closing(sqlite3.connect(str(backup))) as snapshot:
            source.backup(snapshot)
            if snapshot.execute("PRAGMA integrity_check").fetchone()[0] != 'ok':
                raise RuntimeError("备份完整性校验失败")
    from grid_database import DatabaseManager
    db = DatabaseManager(str(path))
    try:
        db.init_grid_tables()
        with db._write_transaction():
            inspect_clear(db.conn, account, session_id, expected_volume)
            db.record_cleared_grid_inventory(session_id, result['observed_at'], evidence)
            summary = db.get_grid_ledger_summary(session_id)
            if summary['open_volume'] != 0 or summary['external_exit_volume'] != expected_volume:
                raise RuntimeError("核销后数量不一致，回滚本次修复")
        result.update(applied=True, backup=str(backup), after=summary)
        return result
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True)
    parser.add_argument('--account', required=True)
    parser.add_argument('--session-id', required=True, type=int)
    parser.add_argument('--expected-volume', required=True, type=int)
    parser.add_argument('--evidence', required=True)
    parser.add_argument('--backup-dir')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(repair(args.db, args.account, args.session_id, args.expected_volume,
                            args.evidence, args.apply, args.backup_dir),
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
