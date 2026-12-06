from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import AppConfig
from .db import InventoryDatabase
from .indexer import MediaIndexer
from .server import prepare_database, serve
from .writer import GPSWriter


DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "data" / "config.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="CPhotos GPS 本機唯讀建庫工具")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="設定檔路徑")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="啟動本機 Web 介面")
    commands.add_parser("status", help="輸出資料庫摘要")
    scan = commands.add_parser("scan", help="在終端執行一個唯讀掃描")
    scan.add_argument("root_id", type=int)
    write_plan = commands.add_parser("write-plan", help="準備逐張交易式 GPS 寫入批次")
    write_plan.add_argument("match_run_id", type=int)
    write_plan.add_argument("--limit", type=int, default=10)
    write_plan.add_argument("--backup-dir", default=str(DEFAULT_CONFIG.parent / "write-backups"))
    write_execute = commands.add_parser("write-execute", help="執行已準備的 GPS 寫入批次")
    write_execute.add_argument("write_run_id", type=int)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = AppConfig.load(args.config)
    prepare_database(config)
    if args.command == "serve":
        serve(config)
        return 0
    if args.command == "status":
        with InventoryDatabase(config.database_path, read_only=True) as database:
            print(json.dumps(database.summary(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "scan":
        progress = lambda value: print(json.dumps(value.to_dict(), ensure_ascii=False), flush=True)
        indexer = MediaIndexer(
            config.database_path,
            exiftool_path=config.exiftool_path,
            inventory_batch_size=config.inventory_batch_size,
            metadata_batch_size=config.metadata_batch_size,
            progress_callback=progress,
        )
        indexer.scan_root(args.root_id)
        return 0
    if args.command == "write-plan":
        writer = GPSWriter(config.database_path, exiftool_path=config.exiftool_path)
        result = writer.prepare(args.match_run_id, args.backup_dir, args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "write-execute":
        progress = lambda value: print(
            json.dumps({"type": "gps_write_progress", **value}, ensure_ascii=False),
            flush=True,
        )
        writer = GPSWriter(
            config.database_path,
            exiftool_path=config.exiftool_path,
            progress_callback=progress,
        )
        result = writer.execute(args.write_run_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    return 2
