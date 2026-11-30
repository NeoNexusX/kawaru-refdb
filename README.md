# Kawaru RefDB

HMDB 和 KEGG 的公开只读查询服务。数据通过独立命令导入，查询容器和导入容器共用一个 MariaDB 账号。服务与 Kawaru 共用 MariaDB 实例，默认使用 `kawaru_refdb` 数据库。

- [测试服、正式服部署与数据导入](docs/deployment.md)
- [接口指南](docs/api.md)

## 本地验证

```sh
uv sync --locked
uv run pytest -q
uv run python -m tools.refdb_sync --help
```

数据包可离线校验，SQLite、版本目录和引用文件遵循部署指南中的布局。

```sh
uv run python -m tools.refdb_sync --dataset kegg --dir /path/to/kegg-2026-11-18 --dry-run
```
