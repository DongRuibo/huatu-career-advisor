# 面试演示用启动入口。复用现有回归场景的固定模型响应，并把数据写入临时 schema。

import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from psycopg import sql

from app.db import connect
from app.etl import import_workbook
from app.extractor import EXTRACTION_PROMPT
from app.main import app, get_model
from test_scenarios_integration import ScenarioModel


class SpeechDemoModel(ScenarioModel):
    def complete_json(self, system_prompt, user_input):
        if system_prompt == EXTRACTION_PROMPT:
            return super().complete_json(system_prompt, user_input)
        # 讲解和报告沿用已有的本地资料回退，无需连接任何模型服务。
        raise ValueError("演示模式使用本地资料")


@asynccontextmanager
async def isolated_demo(_app):
    name = sql.Identifier(f"huatu_test_speech_{uuid4().hex}")
    schema = Path(__file__).resolve().parents[1] / "sql" / "schema.sql"
    with connect() as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(name))
    before = os.environ.get("PGOPTIONS")
    os.environ["PGOPTIONS"] = f"-c search_path={name.as_string()}"
    try:
        with connect() as conn:
            conn.execute(schema.read_text(encoding="utf-8"))
        import_workbook()
        _app.dependency_overrides[get_model] = SpeechDemoModel
        yield
    finally:
        if before is None:
            os.environ.pop("PGOPTIONS", None)
        else:
            os.environ["PGOPTIONS"] = before
        with connect() as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))


app.router.lifespan_context = isolated_demo
