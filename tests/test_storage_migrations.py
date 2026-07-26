from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, inspect

from alembic import command

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TABLES = {
    "customers",
    "inventory",
    "orders",
    "order_line_items",
    "audit_log",
    "quarantine",
}


def _alembic_config(db_path: Path) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return cfg


def _table_names(db_path: Path) -> set[str]:
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_upgrade_head_creates_all_tables(tmp_path):
    db_path = tmp_path / "migration.db"
    command.upgrade(_alembic_config(db_path), "head")
    assert EXPECTED_TABLES <= _table_names(db_path)


def test_downgrade_base_removes_all_tables(tmp_path):
    db_path = tmp_path / "migration.db"
    cfg = _alembic_config(db_path)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    assert _table_names(db_path) - {"alembic_version"} == set()


def test_upgrade_after_downgrade_is_idempotent(tmp_path):
    db_path = tmp_path / "migration.db"
    cfg = _alembic_config(db_path)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    assert EXPECTED_TABLES <= _table_names(db_path)
