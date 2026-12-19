# RefDB 部署

RefDB 提供公开的 HMDB 和 KEGG 只读查询。客户端可以直接访问 `/refdb/kegg` 和 `/refdb/hmdb/…`。部署凭证用于拉取镜像、登录服务器和访问数据库。

## 1. 选择部署环境

| RefDB 分支 | RefDB 服务器目录 | `KAWARU_SHARED_NETWORK` | 数据目录 |
|---|---|---|---|
| `dev`（测试服） | `/opt/kawaru-refdb-dev` | `kawaru-dev_default` | `/opt/kawaru-refdb-dev/data` |
| `main`（正式服） | `/opt/kawaru-refdb-prod` | `kawaru-prod_default` | `/opt/kawaru-refdb-prod/data` |

每个环境使用该服务器上现有的 MariaDB，通过 Kawaru 的 Docker 网络访问 `mariadb:3306`。首次部署前，在目标服务器创建上表中的 RefDB 目录，并确认对应的 Kawaru Compose 网络已经存在。

## 2. 准备凭证

| 配置位置 | 名称 | 用途 |
|---|---|---|
| RefDB 仓库的 GitHub Actions Secrets | `ACR_USERNAME`、`ACR_PASSWORD` | 推送和拉取香港 ACR 的 `kawaru/kawaru-refdb` 镜像。先创建镜像仓库并给账号授权。 |
| 同上 | `DEV_SSH_HOST`、`DEV_SSH_USER`、`DEV_SSH_KEY` | 测试服的地址、SSH 用户和私钥。[已经添加到RefDB  仓库] |
| 同上 | `PROD_SSH_HOST`、`PROD_SSH_USER`、`PROD_SSH_KEY` | 正式服的地址、SSH 用户和私钥。【还没添加】 |
| 每台服务器的 RefDB `.env` | `REFDB_DB_USER`、`REFDB_DB_PASSWORD` | API 和导入容器共用的 MariaDB 账号。【需要手动命令设置，最好和主要数据库密码一致】 |

部署用的 SSH 公钥须配置在对应服务器上。SSH 用户须能写入 RefDB 目录并运行 Docker。

首次部署时，连接到对应的mariadb，用 MariaDB 管理员账号执行下面的 SQL，并替换密码。

```sql
CREATE DATABASE IF NOT EXISTS kawaru_refdb CHARACTER SET utf8mb4;

CREATE USER 'refdb'@'%' IDENTIFIED BY '设置一个密码'; 【先改好密码】
GRANT SELECT, INSERT, CREATE, ALTER, DROP, INDEX
  ON `kawaru\_refdb`.* TO 'refdb'@'%';
```

### 创建 `.env`

`.env` 放在对应环境的 RefDB 服务器目录里，与 `compose.yaml` 同级：测试服是 `/opt/kawaru-refdb-dev/.env`，正式服是 `/opt/kawaru-refdb-prod/.env`。Docker Compose 在该目录运行时自动读取它；CD 发布时会先检查它是否存在，缺失则发布失败。

```bash
DEPLOY_ENV=dev                               # 正式服改为 prod
DB_PASSWORD='上面 SQL 中为 refdb 设置的密码'    # 密码里不能有单引号
ENV_FILE="/opt/kawaru-refdb-$DEPLOY_ENV/.env"

env 内容：
KAWARU_SHARED_NETWORK=kawaru-${DEPLOY_ENV}_default
REFDB_DB_HOST=mariadb
REFDB_DB_PORT=3306
REFDB_DB_NAME=kawaru_refdb
REFDB_DB_USER=refdb
REFDB_DB_PASSWORD='${DB_PASSWORD}'
REFDB_HTTP_PORT=8010
REFDB_ROOT_PATH=/refdb
```

`REFDB_HTTP_PORT=8010` 和 `REFDB_ROOT_PATH=/refdb` 须与主仓库的代理配置一致，不要改。

## 3. 放置数据包

在 RefDB 服务器目录下创建 `data/`，把完整的数据集版本目录放进去。Compose 将这个目录只读挂载到 API 和导入容器的 `/data`。**容器运行用户 UID 1000 需要目录的遍历权限和文件的读取权限**。

| 数据包位置 | 导入和运行所需文件 |
|---|---|
| `hmdb-<版本>/` | `hmdb.sqlite`，以及索引指向的 `metabolites/…/*.xml`。目录版本须与 SQLite 的 `meta.version` 一致。 |
| `kegg-<版本>/` | `kegg.sqlite`、`manifest.json` 和 `image/pathway/*.png`。目录版本须与 manifest 一致。 |

### HMDB 分卷上传

上传大小上限是 **1200 MB/件** 时，将 `metabolites/` 下的编号目录分到两个 ZIP 里，保留它们的相对路径。当前测试服上的两份 ZIP 是 `~/归档.zip` 和 `~/归档 2.zip`，分别为约 579 MB 和 737 MB。将两份 ZIP 的 XML 合并解压到同一个 `metabolites/` 目录。

以测试服的 HMDB `2021-10-24` 版本为例，先在测试服 SSH 终端执行。命令识别 ZIP 内已有 `metabolites/` 前缀和直接包含编号目录这两种布局。

路径记得替换，和你解压路径有关系，这个命令注意下

```bash
HMDB_DIR=/opt/kawaru-refdb-dev/data/hmdb-2021-10-24
(
  set -e
  set -o pipefail
  mkdir -p "$HMDB_DIR/metabolites"
  for archive in "$HOME/归档.zip" "$HOME/归档 2.zip"; do
    if unzip -Z1 "$archive" | grep '^metabolites/[0-9][0-9][0-9]/HMDB.*\.xml$' >/dev/null; then
      unzip -oq "$archive" 'metabolites/[0-9][0-9][0-9]/HMDB*.xml' -d "$HMDB_DIR"
    else
      unzip -oq "$archive" '[0-9][0-9][0-9]/HMDB*.xml' -d "$HMDB_DIR/metabolites"
    fi
  done
)
```

最终目录如下。

```text
/opt/kawaru-refdb-dev/data/hmdb-2021-10-24/
├── hmdb.sqlite
└── metabolites/
    ├── 000/HMDB0000001.xml
    └── ...
```

设置容器读权限。这不确定可以发我ls的结果看看

```sh
cd /opt/kawaru-refdb-dev
chmod a+rx data
chmod -R a+rX data/hmdb-2021-10-24
```

完成后再发布或[手动导入 HMDB](#5-手动导入)。直接使用这个版本目录，省略手工 `sha256sum`。首次导入会按 SQLite 索引检查 XML 是否齐全。

## 4. 发布和验证

1. 推送 RefDB 的 `dev` 或 `main`。[RefDB CD](../.github/workflows/cd.yml) 会测试、构建镜像、同步 Compose、拉取镜像、导入数据并启动 API。
2. 在服务器本机请求 `http://127.0.0.1:8010/health` 和 `http://127.0.0.1:8010/kegg` 验证。
3. [Kawaru 主仓库](https://github.com/NeoNexusX/Kawaru)的 Dev CD 和 Prod CD 向各自服务器同步 `nginx/refdb.conf`。首次接入由服务器管理员在现有 HTTPS 站点引用该片段，执行 `nginx -t` 并重新加载 Nginx。
4. 将下方地址替换为当前环境的域名，验证公开接口。 [接口指南](api.md)

```sh
REFDB_URL="https://example.org/refdb"
curl -fsS "$REFDB_URL/kegg"
curl -fsS "$REFDB_URL/hmdb/metabolites/HMDB0000001/xml" -o metabolite.xml
curl -fsS "$REFDB_URL/kegg/pathways/map00010/image" -o pathway.png
```

从旧版 Kawaru 升级时，如果业务配置仍有顶层 `refdb:` 段，先移除该段再发布主站。

## 5. 手动导入

```sh
docker compose run --rm -T import --dataset hmdb
docker compose run --rm -T import --dataset kegg
```

导入按数据集查找最新目录。版本和表结构一致时会跳过。导入命令验证 SQLite 及相关 XML 或 PNG，写入临时表后切换。更换数据版本时，可以针对对应数据集单独执行导入命令。

需要重新导入或明确选择旧版时，也可以指定版本目录。

```sh
docker compose run --rm -T import --dataset kegg --dir /data/kegg-2026-11-18 --yes
```

成功发布后，CD 会将已部署镜像标为本地的 `kawaru-refdb:local`，供上述手动命令使用。

从已克隆的源码手动首发时，先运行 `docker compose build api`，导入完成后再运行 `docker compose up -d --no-build --wait api`。
