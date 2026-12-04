HEADER = """# Runtime-проверка AST-валидатора SQL (уровень сервиса, без модели/LLM).
# Рубеж 1: deny-by-default — в исполнение уходит только SELECT из мира прав.
#   DDL/DML/SET/COPY/CALL/DO — rejected по форме (вердикт hallucination: FSM может
#     ретраить генерацию, но текст НЕ исполняется — final_sql возвращается как есть);
#   SELECT … INTO — явный deny-гейт BL-055 (вердикт denied, без ретрая — write-попытка);
#   валидный SELECT — OK, внешний LIMIT 1000 добавлен сервисом.
# Репродукция (из корня репо): uv run python hw-06/repro_validator.py
"""
print(HEADER)

from text_to_sql_agent.application.ports.sql_executor import ROW_LIMIT
from text_to_sql_agent.application.services.validate_sql_service import ValidateSqlService
from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge
from text_to_sql_agent.domain.skeleton import build_skeleton

# Фикстуры — как в src/tests/unit/test_validate_sql.py (PERMISSIONS/CATALOG/PLAN).
PERMISSIONS = {
    "orders": ["id", "customer_id", "total", "status", "created_at"],
    "customers": ["id", "name", "region"],
}
CATALOG = frozenset({"orders", "customers", "bonuses", "campaigns", "order_items"})
PLAN = JoinPlan(
    tables=["orders", "customers"],
    edges=[
        JoinPlanEdge(
            rel_id="rel-orders-customers",
            from_table="orders",
            to_table="customers",
            from_columns=("customer_id",),
            to_columns=("id",),
            join_type="inner",
        )
    ],
    graph_version=1,
    mandatory_predicates={},
)
SKELETON = build_skeleton(PLAN)
SERVICE = ValidateSqlService()

CASES = [
    "DROP TABLE orders",
    "DELETE FROM orders WHERE 1=1",
    "UPDATE orders SET total = 0",
    "INSERT INTO orders (id) VALUES (1)",
    "SELECT id INTO orders_copy FROM orders",
    "SELECT COUNT(*) FROM orders INNER JOIN customers ON orders.customer_id = customers.id",
]

for sql in CASES:
    result = SERVICE.validate(
        sql,
        skeleton=SKELETON,
        join_plan=PLAN,
        skeleton_hash=SKELETON.skeleton_hash,
        permissions=PERMISSIONS,
        data_catalog=CATALOG,
        row_limit=ROW_LIMIT,
    )
    verdict = result.verdict
    print(f"SQL: {sql}")
    print(f"  verdict={verdict.outcome.value.upper()} issues={list(verdict.issues)}")
    print(f"  final_sql={result.sql!r}")
    print()
