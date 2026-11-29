# SPDX-License-Identifier: GPL-3.0-or-later
"""插件持久化与敏感数据加密。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import sqlite3
import stat
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from cryptography.fernet import Fernet, InvalidToken

from astrbot_plugin_nikke.core.cookie_utils import parse_cookie


SCHEMA_NAME = "nikke"
_KEY_CREATE_RETRIES = 20
_KEY_CREATE_RETRY_DELAY = 0.05
SCHEMA_VERSION = 3


def _game_identity_changed(
    old_uid: Any, old_openid: Any, new_uid: Any, new_openid: Any
) -> bool:
    """游戏身份 (game_uid, game_openid) 是否变化；旧记录缺 openid 时只比较 uid。"""
    old_uid, new_uid = str(old_uid or "").strip(), str(new_uid or "").strip()
    old_openid, new_openid = str(old_openid or "").strip(), str(new_openid or "").strip()
    if old_uid != new_uid:
        return True
    return bool(old_openid and new_openid and old_openid != new_openid)


def encryption_key_ready(key_path: Path) -> bool:
    """只读判断密钥来源是否就绪，不创建文件，也不读取文件密钥内容。

    设置了 NIKKE_ENCRYPTION_KEY 时以其合法性为准（此时不会生成 secret.key）；
    否则要求 key_path 是普通文件（不跟随符号链接）。文件内容在 NikkeStore 启动时已校验。
    """
    env_key = os.getenv("NIKKE_ENCRYPTION_KEY", "").strip()
    try:
        if env_key:
            NikkeStore.validate_fernet_key(env_key)
            return True
        return stat.S_ISREG(os.lstat(key_path).st_mode)
    except (OSError, ValueError):
        return False


class NikkeStore:
    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "nikke.sqlite3"
        self.key_path = self.data_dir / "secret.key"
        self._lock = threading.RLock()
        # 记录当前已配置 WAL 模式的文件身份，避免盲目依赖进程级布尔值
        self._active_db_identity: tuple[int, int, int] | None = None
        self._cipher = Fernet(self._load_or_create_key())
        self._init_db()

    @staticmethod
    def validate_fernet_key(key: bytes | str) -> bytes:
        """语义校验 Fernet 密钥：必须是合法 URL-safe Base64 编码，且解码后恰好为 32 字节。"""
        if isinstance(key, str):
            try:
                raw = key.encode("ascii")
            except UnicodeEncodeError:
                raise ValueError("NIKKE_ENCRYPTION_KEY 必须为 ASCII 编码字符串") from None
        else:
            raw = bytes(key)

        # 校验字符集与形式：URL-safe Base64 规范（43 字符由 A-Za-z0-9_- 组成，末尾 1 个 '=' 填充）
        if not re.fullmatch(rb"[A-Za-z0-9_-]{43}=", raw):
            raise ValueError(
                "NIKKE_ENCRYPTION_KEY 格式无效：必须是 44 字符的合法 URL-safe Base64 字符串（以 '=' 结尾）"
            )

        try:
            decoded = base64.urlsafe_b64decode(raw)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("NIKKE_ENCRYPTION_KEY Base64 解码失败") from exc

        if len(decoded) != 32:
            raise ValueError(
                f"NIKKE_ENCRYPTION_KEY 解码后长度无效：期望恰好 32 字节（实际 {len(decoded)} 字节）"
            )

        try:
            Fernet(raw)
        except Exception as exc:
            raise ValueError("NIKKE_ENCRYPTION_KEY 不是合法的 Fernet 密钥") from exc

        return raw

    def _load_or_create_key(self) -> bytes:
        env_key = os.getenv("NIKKE_ENCRYPTION_KEY", "").strip()
        if env_key:
            return self.validate_fernet_key(env_key)
        if self.key_path.exists():
            return self._read_existing_key()
        key = Fernet.generate_key()
        try:
            # O_EXCL 原子创建并在创建瞬间即为 0600，避免 write+chmod 的权限窗口和并发覆写。
            descriptor = os.open(
                self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
        except FileExistsError:
            return self._read_existing_key()
        try:
            view = memoryview(key)
            while view:
                written = os.write(descriptor, view)
                view = view[written:]
            os.fsync(descriptor)
        except BaseException:
            os.close(descriptor)
            self.key_path.unlink(missing_ok=True)
            raise
        os.close(descriptor)
        return key

    def _read_existing_key(self) -> bytes:
        """读取已有密钥；并发创建者可能尚未写完，短暂等待非空内容。"""
        key = b""
        for _ in range(_KEY_CREATE_RETRIES):
            key = self.key_path.read_bytes().strip()
            if key:
                break
            time.sleep(_KEY_CREATE_RETRY_DELAY)
        return self.validate_fernet_key(key)

    def has_valid_key(self) -> bool:
        """统一判断加密密钥是否就绪：合法的 NIKKE_ENCRYPTION_KEY 或普通文件 secret.key。"""
        return encryption_key_ready(self.key_path)

    def _ensure_wal_mode(self, conn: sqlite3.Connection) -> None:
        """按实际数据库文件身份维护 WAL 模式。
        若底层数据库文件被外部替换、重建或恢复，能自动感知并重新初始化 WAL 模式。
        """
        try:
            st = self.db_path.stat()
            file_id = (st.st_dev, st.st_ino, st.st_ctime_ns)
        except OSError:
            file_id = None

        if getattr(self, "_active_db_identity", None) != file_id:
            conn.execute("PRAGMA journal_mode=WAL")
            self._active_db_identity = file_id

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """提供带明确关闭动作的 SQLite 连接上下文。"""
        conn = sqlite3.connect(self.db_path, timeout=20)
        try:
            conn.row_factory = sqlite3.Row
            self._ensure_wal_mode(conn)
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        """在一个显式事务中创建基础表并执行可重复的 schema migration。"""
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            try:
                conn.execute("BEGIN IMMEDIATE")
                self._create_base_schema(conn)
                self._apply_schema_migrations(conn)
            except Exception:
                raise

    @staticmethod
    def _create_base_schema(conn: sqlite3.Connection) -> None:
        """逐条执行 DDL，避免 executescript 隐式提交破坏回滚。"""
        statements = (
            """
            CREATE TABLE IF NOT EXISTS bind_sessions (
                token_hash TEXT PRIMARY KEY,
                qq_id TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                used_at INTEGER,
                status TEXT NOT NULL DEFAULT 'pending',
                error TEXT NOT NULL DEFAULT ''
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS accounts (
                qq_id TEXT PRIMARY KEY,
                cookie_cipher BLOB NOT NULL,
                game_uid TEXT NOT NULL,
                game_openid TEXT NOT NULL DEFAULT '',
                nickname TEXT NOT NULL DEFAULT '',
                role_name TEXT NOT NULL DEFAULT '',
                area_id TEXT NOT NULL DEFAULT '',
                push_enabled INTEGER NOT NULL DEFAULT 1,
                auto_daily_enabled INTEGER NOT NULL DEFAULT 0,
                cookie_valid INTEGER NOT NULL DEFAULT 1,
                updated_at INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS action_runs (
                run_key TEXT PRIMARY KEY,
                qq_id TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS schema_meta (
                schema_name TEXT PRIMARY KEY,
                schema_version INTEGER NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_bind_expiry ON bind_sessions(expires_at)",
            "CREATE INDEX IF NOT EXISTS idx_run_created ON action_runs(created_at)",
            "CREATE INDEX IF NOT EXISTS idx_run_action ON action_runs(action)",
        )
        for statement in statements:
            conn.execute(statement)

    def _apply_account_migrations(self, conn: sqlite3.Connection) -> None:
        """把旧账号表补齐到当前字段合同；只添加兼容字段，不丢失旧数据。"""
        columns = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
        if "xcommon_cipher" not in columns:
            conn.execute("ALTER TABLE accounts ADD COLUMN xcommon_cipher BLOB NOT NULL DEFAULT X''")
        if "user_agent" not in columns:
            conn.execute("ALTER TABLE accounts ADD COLUMN user_agent TEXT NOT NULL DEFAULT ''")
        if "auto_daily_enabled" not in columns:
            # 旧账号默认关闭自动写操作，必须由账号所有者显式开启。
            conn.execute("ALTER TABLE accounts ADD COLUMN auto_daily_enabled INTEGER NOT NULL DEFAULT 0")
        if "binding_generation" not in columns:
            conn.execute("ALTER TABLE accounts ADD COLUMN binding_generation TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE accounts SET binding_generation=lower(hex(randomblob(16)))")
        if "session_material_cipher" not in columns:
            conn.execute("ALTER TABLE accounts ADD COLUMN session_material_cipher BLOB NOT NULL DEFAULT X''")

    def _apply_schema_migrations(self, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT schema_version FROM schema_meta WHERE schema_name=?",
            (SCHEMA_NAME,),
        ).fetchone()
        if row is None:
            current_version = None
        else:
            raw_version = row[0]
            try:
                current_version = int(raw_version)
            except (TypeError, ValueError, OverflowError) as exc:
                raise RuntimeError("数据库 schema 版本无效") from exc
            if (
                isinstance(raw_version, bool)
                or not isinstance(raw_version, int)
                or raw_version < 0
                or current_version != raw_version
            ):
                raise RuntimeError("数据库 schema 版本无效")
            if current_version > SCHEMA_VERSION:
                raise RuntimeError("数据库 schema 高于当前插件，请先升级插件")

        self._apply_account_migrations(conn)
        if current_version is None:
            conn.execute(
                "INSERT INTO schema_meta(schema_name,schema_version) VALUES(?,?)",
                (SCHEMA_NAME, SCHEMA_VERSION),
            )
        elif current_version < SCHEMA_VERSION:
            conn.execute(
                "UPDATE schema_meta SET schema_version=? WHERE schema_name=?",
                (SCHEMA_VERSION, SCHEMA_NAME),
            )

    @staticmethod
    def token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def parse_cookie(cookie: str) -> dict[str, str]:
        """Cookie 字符串解析；委托至共享实现。"""
        return parse_cookie(cookie)

    def create_bind_session(
        self, token: str, qq_id: str, ttl: int = 600, *, status: str
    ) -> None:
        now = int(time.time())
        digest = self.token_hash(token)
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM bind_sessions WHERE expires_at < ?", (now,))
            conn.execute(
                "INSERT INTO bind_sessions(token_hash, qq_id, created_at, expires_at, status) VALUES(?,?,?,?,?)",
                (digest, str(qq_id), now, now + ttl, str(status)),
            )

    def get_bind_session(self, token: str) -> dict[str, Any] | None:
        digest = self.token_hash(token)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM bind_sessions WHERE token_hash=?", (digest,)
            ).fetchone()
        return dict(row) if row else None

    def fail_bind_session(self, token: str, error: str, *, status: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE bind_sessions SET status=?, error=? WHERE token_hash=? AND used_at IS NULL",
                (str(status), error[:240], self.token_hash(token)),
            )

    def consume_bind_session(
        self,
        token: str,
        cookie: str,
        game_uid: str,
        game_openid: str,
        nickname: str,
        role_name: str,
        area_id: str,
        x_common_params: str = "",
        user_agent: str = "",
        *,
        success_status: str,
        session_material: dict[str, Any] | None = None,
    ) -> str:
        now = int(time.time())
        digest = self.token_hash(token)
        encrypted = self._cipher.encrypt(cookie.encode("utf-8"))
        encrypted_xcommon = self._cipher.encrypt(x_common_params.encode("utf-8")) if x_common_params else b""
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM bind_sessions WHERE token_hash=?", (digest,)
            ).fetchone()
            if not row or row["expires_at"] < now or row["used_at"] is not None:
                raise ValueError("绑定链接无效、已使用或已过期")
            qq_id = str(row["qq_id"])
            previous = conn.execute(
                "SELECT game_uid, game_openid FROM accounts WHERE qq_id=?", (qq_id,)
            ).fetchone()
            conn.execute(
                """
                INSERT INTO accounts(
                    qq_id,cookie_cipher,game_uid,game_openid,nickname,role_name,area_id,updated_at,xcommon_cipher,user_agent
                ) VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(qq_id) DO UPDATE SET
                    cookie_cipher=excluded.cookie_cipher,
                    game_uid=excluded.game_uid,
                    game_openid=excluded.game_openid,
                    nickname=excluded.nickname,
                    role_name=excluded.role_name,
                    area_id=excluded.area_id,
                    xcommon_cipher=excluded.xcommon_cipher,
                    user_agent=excluded.user_agent,
                    cookie_valid=1,
                    updated_at=excluded.updated_at
                """,
                (qq_id, encrypted, game_uid, game_openid, nickname, role_name, area_id, now, encrypted_xcommon, user_agent),
            )
            if previous is not None and _game_identity_changed(
                previous["game_uid"], previous["game_openid"], game_uid, game_openid
            ):
                # 换绑到不同游戏身份：撤销继承的自动授权；action_runs 历史及其
                # 未决结果保护按游戏身份隔离，此处不触碰。
                conn.execute(
                    "UPDATE accounts SET auto_daily_enabled=0 WHERE qq_id=?", (qq_id,)
                )
                conn.execute(
                    "DELETE FROM settings WHERE key=?", (f"daily_scope_v2:{qq_id}",)
                )
            conn.execute(
                "UPDATE bind_sessions SET used_at=?, status=?, error='' WHERE token_hash=?",
                (now, str(success_status), digest),
            )
            material = self._cipher.encrypt(json.dumps(session_material or {}, ensure_ascii=False).encode("utf-8"))
            conn.execute("UPDATE accounts SET binding_generation=?,session_material_cipher=? WHERE qq_id=?",
                         (os.urandom(16).hex(), material, qq_id))
        return qq_id

    def get_account(self, qq_id: str, with_cookie: bool = True) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE qq_id=?", (str(qq_id),)).fetchone()
        if not row:
            return None
        account = dict(row)
        account["binding_revision"] = hashlib.sha256(account["cookie_cipher"]).hexdigest()
        if with_cookie:
            # 密文每次重新绑定均变化，用不可逆指纹使短时查询缓存立即失效。
            account["binding_revision"] = hashlib.sha256(account["cookie_cipher"]).hexdigest()
            try:
                account["cookie"] = self._cipher.decrypt(account.pop("cookie_cipher")).decode("utf-8")
                encrypted_xcommon = account.pop("xcommon_cipher", b"")
                account["x_common_params"] = (
                    self._cipher.decrypt(encrypted_xcommon).decode("utf-8") if encrypted_xcommon else ""
                )
                material = account.pop("session_material_cipher", b"")
                account["session_material"] = json.loads(self._cipher.decrypt(material).decode("utf-8")) if material else {}
            except InvalidToken as exc:
                raise RuntimeError("账号凭证无法解密，请重新绑定") from exc
        else:
            account.pop("cookie_cipher", None)
            account.pop("xcommon_cipher", None)
            account.pop("session_material_cipher", None)
        return account

    def list_accounts(
        self,
        push_only: bool = False,
        with_cookie: bool = True,
        auto_daily_only: bool = False,
    ) -> list[dict[str, Any]]:
        """单次查询返回全部账号；cookie 解密在内存中逐行完成。"""
        query = "SELECT * FROM accounts"
        conditions: list[str] = []
        if push_only:
            conditions.append("push_enabled=1")
        if auto_daily_only:
            conditions.append("auto_daily_enabled=1")
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(query).fetchall()]
        results: list[dict[str, Any]] = []
        for account in rows:
            account["binding_revision"] = hashlib.sha256(account["cookie_cipher"]).hexdigest()
            if with_cookie:
                try:
                    account["cookie"] = self._cipher.decrypt(
                        account.pop("cookie_cipher")
                    ).decode("utf-8")
                    encrypted_xcommon = account.pop("xcommon_cipher", b"")
                    account["x_common_params"] = (
                        self._cipher.decrypt(encrypted_xcommon).decode("utf-8")
                        if encrypted_xcommon
                        else ""
                    )
                    material = account.pop("session_material_cipher", b"")
                    account["session_material"] = json.loads(self._cipher.decrypt(material).decode("utf-8")) if material else {}
                except InvalidToken:
                    # 凭证损坏的账号跳过，不中断整体列表。
                    continue
            else:
                account.pop("cookie_cipher", None)
                account.pop("xcommon_cipher", None)
                account.pop("session_material_cipher", None)
            results.append(account)
        return results

    def delete_account(self, qq_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM accounts WHERE qq_id=?", (str(qq_id),))
        return cur.rowcount > 0

    def set_push(self, qq_id: str, enabled: bool) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE accounts SET push_enabled=? WHERE qq_id=?",
                (1 if enabled else 0, str(qq_id)),
            )
        return cur.rowcount > 0

    def set_auto_daily(self, qq_id: str, enabled: bool) -> bool:
        """记录账号所有者对定时签到的显式同意，不触发任何签到请求。"""
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE accounts SET auto_daily_enabled=? WHERE qq_id=?",
                (1 if enabled else 0, str(qq_id)),
            )
        return cur.rowcount > 0

    def mark_cookie_invalid(self, qq_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE accounts SET cookie_valid=0 WHERE qq_id=?", (str(qq_id),))

    def set_setting(self, key: str, value: Any) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, payload),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def compare_and_set_setting(self, key: str, expected: Any, value: Any) -> bool:
        """只在设置仍是读取时的值时写入，供一次性验证原子消费。"""
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            if expected is None:
                result = conn.execute(
                    "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) "
                    "DO UPDATE SET value=excluded.value WHERE settings.value='null'",
                    (key, payload),
                )
            else:
                result = conn.execute(
                    "UPDATE settings SET value=? WHERE key=? AND value=?",
                    (payload, key, json.dumps(expected, ensure_ascii=False)),
                )
        return result.rowcount == 1

    def claim_run(
        self, run_key: str, qq_id: str, action: str, *, initial_status: str
    ) -> bool:
        """原子创建运行记录；初始状态由调用方的领域合同提供。"""
        try:
            with self._lock, self._connect() as conn:
                conn.execute(
                    "INSERT INTO action_runs(run_key,qq_id,action,status,created_at) VALUES(?,?,?,?,?)",
                    (run_key, str(qq_id), action, str(initial_status), int(time.time())),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def reserve_run(self, scope: str, key: str, qq_id: str, action: str, *, limit: int,
                    blocking_statuses: set[str], initial_status: str, detail: str = "",
                    budget_exempt_statuses: frozenset[str] | set[str] = frozenset()) -> bool:
        """同一事务检查作用域预算、未决记录及去重，再持久化调用方给定的意图。

        budget_exempt_statuses 中的记录（如确认未发送）仍参与去重，但不占用预算。
        """
        if not key.startswith(scope + ":") or limit <= 0:
            return False
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT run_key,status FROM action_runs WHERE substr(run_key,1,?)=?",
                                (len(scope) + 1, scope + ":")).fetchall()
            used = sum(1 for r in rows if r["status"] not in budget_exempt_statuses)
            if used >= limit or any(r["status"] in blocking_statuses or r["run_key"] == key for r in rows):
                return False
            conn.execute("INSERT INTO action_runs(run_key,qq_id,action,status,detail,created_at) VALUES(?,?,?,?,?,?)",
                         (key, str(qq_id), action, initial_status, detail[:500], int(time.time())))
        return True

    def replace_session(self, account, cookie: str, material: dict[str, Any]) -> bool:
        """加密后以绑定代次及旧密文指纹做事务比较替换；失败保持原凭证。"""
        encrypted = self._cipher.encrypt(cookie.encode("utf-8"))
        encrypted_material = self._cipher.encrypt(json.dumps(material, ensure_ascii=False).encode("utf-8"))
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT cookie_cipher,binding_generation FROM accounts WHERE qq_id=?",
                               (str(account["qq_id"]),)).fetchone()
            if (not row or row["binding_generation"] != account.get("binding_generation")
                    or hashlib.sha256(row["cookie_cipher"]).hexdigest() != account.get("binding_revision")):
                return False
            conn.execute("UPDATE accounts SET cookie_cipher=?,session_material_cipher=?,cookie_valid=1,updated_at=? WHERE qq_id=?",
                         (encrypted, encrypted_material, int(time.time()), str(account["qq_id"])))
        return True

    def get_run(self, run_key: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT run_key,qq_id,action,status,detail,created_at FROM action_runs WHERE run_key=?",
                (run_key,),
            ).fetchone()
        return dict(row) if row else None

    def list_runs(self, *, action: str | None = None) -> list[dict[str, Any]]:
        """按可选 action 字段读取运行记录，不解释运行键或状态语义。"""
        with self._lock, self._connect() as conn:
            if action is None:
                rows = conn.execute(
                    "SELECT run_key,qq_id,action,status,detail,created_at FROM action_runs"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT run_key,qq_id,action,status,detail,created_at "
                    "FROM action_runs WHERE action=?",
                    (str(action),),
                ).fetchall()
        return [dict(row) for row in rows]

    def transition_run(
        self,
        run_key: str,
        *,
        from_statuses: set[str],
        to_status: str,
        detail: str = "",
        stale_after: int | None = None,
        refresh_created_at: bool = False,
    ) -> bool:
        """按调用方提供的前置状态与目标状态，原子迁移运行记录。"""
        allowed = sorted(str(status) for status in from_statuses)
        if not allowed:
            return False
        now = int(time.time())
        assignments = "status=?,detail=?"
        params: list[Any] = [str(to_status), detail[:500]]
        if refresh_created_at:
            assignments += ",created_at=?"
            params.append(now)
        conditions = ["run_key=?", "status IN (" + ",".join("?" for _ in allowed) + ")"]
        params.extend([run_key, *allowed])
        if stale_after is not None:
            conditions.append("created_at<=?")
            params.append(now - stale_after)
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE action_runs SET {assignments} WHERE "
                + " AND ".join(conditions),
                params,
            )
        return cursor.rowcount == 1

    def finish_run(self, run_key: str, status: str, detail: str = "") -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE action_runs SET status=?, detail=? WHERE run_key=?",
                (status, detail[:500], run_key),
            )
