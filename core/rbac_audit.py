"""RBAC 審計紀錄的共用寫入入口。"""

_INSERT_RBAC_AUDIT_SQL = """
    INSERT INTO rbac_audit_logs (guild_id, action, role_id, command_name, operator_id, authority_role)
    VALUES ($1, $2, $3, $4, $5, $6)
"""


async def record_rbac_audit(
    conn,
    *,
    guild_id: int,
    action: str,
    role_id: int,
    command_name: str,
    operator_id: int,
    authority_role: str,
) -> None:
    await conn.execute(
        _INSERT_RBAC_AUDIT_SQL,
        guild_id,
        action,
        role_id,
        command_name,
        operator_id,
        authority_role,
    )
