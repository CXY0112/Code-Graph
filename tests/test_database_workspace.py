import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from codegraph.agent_api import AgentQuery
from codegraph.frontend import RUNNER
from codegraph.precision import entry_points
from codegraph.sql_queries import sqlglot
from codegraph.workspace import index_workspace


class DatabaseWorkspaceTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def relations(self, index, node_id, **options):
        params = {key: [str(value)] for key, value in {"id": node_id, **options}.items()}
        return AgentQuery(index, "http://127.0.0.1:8765", params).respond("relations")["edges"]

    @unittest.skipUnless(sqlglot and shutil.which("node") and (RUNNER.parent.parent / "node_modules/typescript/package.json").is_file(),
                         "Install SQLGlot and TypeScript with pip and npm ci")
    def test_page_to_sqlite_and_back_to_independent_writer(self):
        self.write("package.json", '{"dependencies":{"next":"15.5.11","react":"19.2.1"}}')
        self.write("app/page.tsx", 'export default function Page() { return <button onClick={load}>Open</button>; }\n'
                   'function load() { return fetch("/api/orders"); }\n')
        self.write("backend/read.py", 'from fastapi import FastAPI\nimport sqlite3 as db\napp = FastAPI()\n'
                   '@app.get("/api/orders")\ndef read_orders():\n'
                   '    with db.connect("./store.db") as connection:\n'
                   '        return connection.execute("SELECT id FROM main.Orders").fetchall()\n')
        self.write("backend/write.py", 'from sqlite3 import connect\nfrom pathlib import Path\n'
                   'def write_order(order):\n    sql = Path(__file__).with_name("write.sql").read_text()\n'
                   '    with connect("store.db") as connection:\n        connection.cursor().execute(sql, (order,))\n')
        self.write("backend/write.sql", '-- dialect: sqlite\n-- A separate writer.\nINSERT INTO orders VALUES (?);\n')
        index = index_workspace(self.root)
        page = next(node for node in index.nodes.values() if node["kind"] == "route" and node["name"] == "/")
        table, = [node for node in index.nodes.values() if node.get("subtype") == "sql-table"]
        edges = self.relations(index, page["id"], depth=5)
        self.assertIn("request", {edge["kind"] for edge in edges})
        read, = [edge for edge in edges if edge["kind"] == "read"]
        self.assertEqual((read["source"], read["evidence"]["path"], read["evidence"]["start"]), (table["id"], "backend/read.py", 7))
        write, = self.relations(index, table["id"], kind="write")
        self.assertEqual((write["target"], write["evidence"]["path"], write["evidence"]["start"]), (table["id"], "backend/write.sql", 3))
        execution, = self.relations(index, write["source"], kind="call")
        self.assertEqual((execution["evidence"]["path"], execution["evidence"]["start"]), ("backend/write.py", 6))
        self.assertEqual((execution["query"]["dialect"], execution["query"]["evidence"]["start"]), ("sqlite", 3))
        self.assertIn("INSERT INTO", index.preview(write["source"])["lines"][0])
        self.assertEqual({node["name"] for node in entry_points(index, table)}, {"read_orders", "write_order"})

    @unittest.skipUnless(sqlglot, "Install SQLGlot with pip")
    def test_mysql_reads_and_writes_and_separates_schemas(self):
        self.write("writer.py", 'import pymysql\n'
                   'def write():\n    conn = pymysql.connect(host="mysql", database="first")\n'
                   '    conn.cursor().execute("INSERT INTO `orders` (id) WITH tmp AS (SELECT id FROM staging) "\n'
                   '                          "SELECT id FROM tmp WHERE id > %(minimum)s", {"minimum": 0})\n')
        self.write("reader.py", 'import mysql.connector as driver\n'
                   'def read():\n    a = driver.connect(host="mysql", database="first").cursor()\n'
                   '    b = driver.connect(host="mysql", database="second").cursor()\n'
                   '    a.execute("SELECT * FROM first.`orders` WHERE id = %s", (1,))\n'
                   '    b.execute("SELECT * FROM `orders`")\n'
                   '    a.execute("DELETE a FROM legacy a JOIN lookup b ON a.id=b.id")\n'
                   '    a.execute("UPDATE legacy a JOIN lookup b ON a.id=b.id SET b.id=0")\n'
                   '    a.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")\n')
        self.write("async_reader.py", 'from aiomysql import create_pool\n'
                   'async def read():\n    pool = await create_pool(host="mysql", db="first")\n'
                   '    async with pool.acquire() as conn, conn.cursor() as cursor:\n'
                   '        await cursor.execute("SELECT * FROM orders WHERE id=%s", (1,))\n')
        index = index_workspace(self.root)
        self.assertFalse(any("数据库语句无法解析" in warning for warning in index.graph["warnings"]))
        tables = {node["qualified"]: node for node in index.nodes.values() if node.get("subtype") == "sql-table"}
        self.assertEqual(set(tables), {"first.orders", "second.orders", "first.staging", "first.legacy", "first.lookup"})
        expected = {"first.orders": {"read", "write"}, "second.orders": {"read"}, "first.staging": {"read"}}
        for name, kinds in expected.items():
            self.assertEqual({edge["kind"] for edge in self.relations(index, tables[name]["id"])}, kinds)
        readers = self.relations(index, tables["first.orders"]["id"], kind="read")
        self.assertEqual({edge["evidence"]["path"] for edge in readers}, {"reader.py", "async_reader.py"})
        writes = {(index.nodes[edge["target"]]["qualified"], edge["evidence"]["start"])
                  for table in ("first.legacy", "first.lookup")
                  for edge in self.relations(index, tables[table]["id"], kind="write")}
        self.assertEqual(writes, {("first.legacy", 7), ("first.lookup", 8)})

    def test_cypher_static_patterns_and_database_identity(self):
        self.write("graph.py", 'from neo4j import GraphDatabase as Client\n'
                   'driver = Client.driver("neo4j://localhost")\n'
                   'def write():\n    with driver.session(database="catalog") as session:\n'
                   '        session.run("MERGE (p:Paper {name: \'(:Fake)\'})-[:USES]->(:Tool) SET p.rank = 1")\n'
                   'def read():\n    driver.execute_query("MATCH (:Paper)-[:USES]->(:Tool) RETURN 1", database_="catalog")\n'
                   '    driver.execute_query("MATCH (:Paper) RETURN 1", database_="archive")\n')
        self.write("standalone.cypher", '// MATCH (:Comment)\nMATCH (p:`Paper Asset`)\nREMOVE p.retired;\n')
        index = index_workspace(self.root)
        resources = {node["qualified"]: node for node in index.nodes.values() if node["kind"] == "data"}
        self.assertEqual(set(resources), {"catalog.Paper", "catalog.USES", "catalog.Tool", "archive.Paper", "Paper Asset"})
        self.assertEqual(resources["catalog.USES"]["subtype"], "neo4j-relationship")
        for name, kinds in (("catalog.Paper", {"read", "write"}), ("archive.Paper", {"read"}), ("Paper Asset", {"read", "write"})):
            self.assertEqual({edge["kind"] for edge in self.relations(index, resources[name]["id"])}, kinds)

    @unittest.skipUnless(sqlglot, "Install SQLGlot with pip")
    def test_sql_only_dialects_and_missing_optional_analyzer(self):
        self.write("mysql/schema.sql", 'CREATE TABLE `products` (id INT);\n')
        self.write("sqlite/schema.sql", 'CREATE TABLE [products] (id INT);\n')
        self.write("unmarked.sql", 'CREATE TABLE inventory (id INT) ENGINE=InnoDB;\n'
                   'USE archive;\nINSERT IGNORE INTO inventory VALUES (1);\n')
        index = index_workspace(self.root)
        self.assertEqual(index.analyzer["id"], "sqlglot")
        self.assertEqual({node["dialect"] for node in index.nodes.values() if node.get("subtype") == "sql-table"}, {"mysql", "sqlite"})
        inserted = next(node for node in index.nodes.values() if node["kind"] == "query" and node["name"] == "INSERT · inventory")
        self.assertEqual((inserted["path"], inserted["line"], inserted["dialect"]), ("unmarked.sql", 3, "mysql"))
        self.assertEqual(self.relations(index, inserted["id"], kind="write")[0]["label"], "archive.inventory")
        with patch("codegraph.sql_queries.sqlglot", None):
            fallback = index_workspace(self.root)
        self.assertIn("f:mysql/schema.sql", fallback.nodes)
        self.assertFalse(fallback.analyzer["available"])
        self.assertTrue(any("未安装 SQLGlot" in warning for warning in fallback.graph["warnings"]))

    @unittest.skipUnless(sqlglot, "Install SQLGlot with pip")
    def test_column_lineage_with_cte_schema_update_and_ambiguous_join(self):
        self.write("a_transform.sql", '-- dialect: sqlite\n'
                   'WITH raw AS (SELECT amount AS net FROM orders)\n'
                   'INSERT INTO archive (total) SELECT net + 1 FROM raw;\n'
                   'CREATE VIEW result AS SELECT o.* FROM orders o;\n'
                   'UPDATE archive SET total = total + tax WHERE id = 1;\n'
                   'SELECT id FROM orders JOIN uncatalogued ON orders.id = uncatalogued.id;\n')
        self.write("z_schema.sql", '-- dialect: sqlite\nCREATE TABLE orders (id INT, amount INT);\n'
                   'CREATE TABLE archive (id INT, total INT, tax INT);\n')
        index = index_workspace(self.root)
        queries = {node["line"]: node for node in index.nodes.values()
                   if node["kind"] == "query" and node["path"] == "a_transform.sql"}

        def lineage_at(line):
            return {(index.nodes[edge["source"]]["qualified"], index.nodes[edge["target"]]["qualified"])
                    for edge in self.relations(index, queries[line]["id"], kind="lineage")}

        self.assertEqual(lineage_at(2), {("main.orders.amount", "main.archive.total")})
        self.assertEqual(lineage_at(4), {("main.orders.id", "main.result.id"), ("main.orders.amount", "main.result.amount")})
        self.assertEqual(lineage_at(5), {("main.archive.total", "main.archive.total"), ("main.archive.tax", "main.archive.total")})
        self.assertEqual(lineage_at(6), set())
        self.assertEqual({edge["label"] for edge in self.relations(index, queries[6]["id"], kind="column-read")},
                         {"main.orders.id", "main.uncatalogued.id"})

    def test_orm_follows_imported_models_columns_and_query_evidence(self):
        self.write("app/models.py", 'from sqlalchemy.orm import DeclarativeBase, mapped_column\n'
                   'from django.db import models\n'
                   'class Base(DeclarativeBase): pass\n'
                   'class Receipt(Base):\n    __tablename__ = "receipts"\n    number = mapped_column("receipt_id")\n'
                   'class Order(models.Model):\n    state = models.CharField(db_column="order_status")\n'
                   '    class Meta:\n        db_table = "orders"\n')
        self.write("app/db.py", 'from sqlalchemy import create_engine\nfrom sqlalchemy.orm import sessionmaker\n'
                   'factory = sessionmaker(bind=create_engine("sqlite:///local.db"))\n')
        self.write("app/repo.py", 'from .models import Receipt as Row, Order\n'
                   'from sqlalchemy import select\nfrom .db import factory\n\n'
                   'def receipt():\n    with factory() as session:\n'
                   '        statement = select(Row.number).where(Row.number > 0)\n        return session.scalars(statement)\n'
                   'def orders():\n    return Order.objects.filter(state="paid").update(state="archived")\n'
                   'def names():\n    return Order.objects.values("state")\n')
        index = index_workspace(self.root)
        queries = {node["line"]: node for node in index.nodes.values() if node["kind"] == "query"}
        self.assertEqual(set(queries), {8, 10, 12})
        self.assertEqual((queries[8]["orm"], queries[8]["dialect"]), ("sqlalchemy", "sqlite"))
        edge, = self.relations(index, queries[8]["id"], kind="call")
        self.assertEqual((edge["query"]["model"]["path"], edge["query"]["model"]["start"]), ("app/models.py", 4))
        self.assertEqual({site["label"] for site in self.relations(index, queries[8]["id"], kind="column-read")}, {"main.receipts.receipt_id"})
        source, = self.relations(index, queries[8]["id"], kind="lineage")
        self.assertEqual(index.nodes[source["source"]]["qualified"], "main.receipts.receipt_id")
        self.assertEqual({site["label"] for site in self.relations(index, queries[10]["id"], kind="column-write")}, {"orders.order_status"})
        self.assertEqual({site["label"] for site in self.relations(index, queries[12]["id"], kind="column-read")}, {"orders.order_status"})

    @unittest.skipUnless(sqlglot, "Install SQLGlot with pip")
    def test_bounded_sql_string_candidates_keep_known_and_unknown_parts_separate(self):
        self.write("db.py", 'import sqlite3\nconn = sqlite3.connect("data.db")\n'
                   'def resolved():\n    table = "orders"\n    return conn.execute(f"SELECT id FROM {table}")\n'
                   'def runtime(table, value, recent):\n'
                   '    conn.execute(f"SELECT id FROM orders WHERE id = {value}")\n'
                   '    conn.execute("SELECT id FROM {}".format(table))\n'
                   '    suffix = "orders" if recent else "archive"\n    conn.execute("SELECT id FROM " + suffix)\n'
                   '    conn.execute("SELECT id FROM %s" % "payments")\n'
                   '    query = "SELECT id FROM orders"\n    if recent:\n        query += " LIMIT 1"\n    conn.execute(query)\n')
        index = index_workspace(self.root)
        queries = [node for node in index.nodes.values() if node["kind"] == "query"]
        self.assertEqual({node["name"] for node in queries if not node["dynamic"]}, {"SELECT · orders", "SELECT · payments"})
        self.assertEqual({node["name"] for node in queries if node["dynamic"]},
                         {"SELECT · orders", "SELECT · archive", "SELECT · 目标待确认"})
        self.assertFalse(any("__codegraph_sql_unknown__" in node.get("qualified", "") for node in index.nodes.values()))
        runtime = next(node for node in index.nodes.values() if node["kind"] == "function" and node["name"] == "runtime")
        calls = self.relations(index, runtime["id"], kind="call")
        self.assertGreaterEqual(sum(edge["status"] == "candidate" for edge in calls), 6)
        self.assertEqual(sum(edge["status"] == "resolved" for edge in calls), 1)
