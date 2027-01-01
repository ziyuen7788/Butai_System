"""舊版 RBAC 鍵值的相容遷移。

舊版父層鍵若同時仍是現行葉節點指令鍵（例如 election、sticky_roles、
onboarding_setup），不能靠「複製後刪除來源」保持幂等，否則每次啟動都會
重新授予已被撤銷的葉節點權限。這類遷移以 rbac_key_migrations 表記錄，
只展開一次，且保留來源鍵。
"""

LEGACY_RBAC_KEY_MAP: dict[str, tuple[str, ...]] = {
    # 已不再使用的舊鍵：展開後可安全刪除來源。
    "ticket": ("ticket channel",),
    "batch_convert_roles": ("batch convert_roles",),
    "featured_manage": ("featured exclude", "featured include"),
}

LEGACY_RBAC_GROUP_MAP: dict[str, tuple[str, ...]] = {
    # 來源鍵仍是有效的葉節點鍵，因此只展開到其他葉節點，不刪除來源。
    "onboarding_setup": ("onboarding_file",),
    "election": (
        "election_add_candidate_role",
        "election_add_voter_role",
        "election_add_candidate",
        "election_remove_candidate",
        "election_start",
        "election_file",
    ),
    "sticky_roles": ("sticky_assign", "sticky_remove", "sticky_sync_all"),
}

_COPY_PERMISSION_SQL = """
    INSERT INTO rbac_permissions (guild_id, role_id, command_name, status, proposed_by, approved_by, updated_at)
    SELECT guild_id, role_id, $2, status, proposed_by, approved_by, NOW()
    FROM rbac_permissions
    WHERE command_name = $1
    ON CONFLICT (guild_id, role_id, command_name) DO NOTHING
    RETURNING guild_id, role_id, command_name
"""

_CLAIM_MIGRATION_SQL = """
    INSERT INTO rbac_key_migrations (migration_key)
    VALUES ($1)
    ON CONFLICT (migration_key) DO NOTHING
    RETURNING migration_key
"""

_INSERT_MIGRATE_AUDIT_SQL = """
    INSERT INTO rbac_audit_logs (guild_id, action, role_id, command_name, operator_id, authority_role)
    VALUES ($1, 'MIGRATE', $2, $3, 0, $4)
"""


async def migrate_legacy_rbac_keys(db) -> None:
    """將舊授權鍵展開為葉節點鍵；群組型舊鍵只執行一次，且所有實際變動皆寫入審計表。"""
    for old_key, new_keys in LEGACY_RBAC_KEY_MAP.items():
        async with db.acquire() as conn:
            async with conn.transaction():
                for new_key in new_keys:
                    inserted = await conn.fetch(_COPY_PERMISSION_SQL, old_key, new_key)
                    for r in inserted:
                        await conn.execute(
                            _INSERT_MIGRATE_AUDIT_SQL,
                            r["guild_id"], r["role_id"], r["command_name"], f"SYSTEM_MIGRATION ({old_key} -> {new_key})"
                        )
                deleted = await conn.fetch(
                    "DELETE FROM rbac_permissions WHERE command_name = $1 RETURNING guild_id, role_id, command_name",
                    old_key
                )
                for r in deleted:
                    await conn.execute(
                        _INSERT_MIGRATE_AUDIT_SQL,
                        r["guild_id"], r["role_id"], r["command_name"], f"SYSTEM_MIGRATION (CLEANUP {old_key})"
                    )

    for old_key, new_keys in LEGACY_RBAC_GROUP_MAP.items():
        migration_key = f"legacy_leaf_expansion:{old_key}"
        async with db.acquire() as conn:
            async with conn.transaction():
                claimed = await conn.fetchval(_CLAIM_MIGRATION_SQL, migration_key)
                if not claimed:
                    continue
                for new_key in new_keys:
                    inserted = await conn.fetch(_COPY_PERMISSION_SQL, old_key, new_key)
                    for r in inserted:
                        await conn.execute(
                            _INSERT_MIGRATE_AUDIT_SQL,
                            r["guild_id"], r["role_id"], r["command_name"], f"SYSTEM_MIGRATION ({old_key} -> {new_key})"
                        )
