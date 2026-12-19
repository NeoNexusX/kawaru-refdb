# 参考库接口

RefDB 的查询接口可匿名访问。下表使用服务内路径。通过 Kawaru 的公网入口访问时，在路径前添加 `/refdb`，例如 `GET /refdb/kegg`。

| 请求 | 返回 |
|---|---|
| `GET /hmdb/metabolites/HMDB0000001/xml` | HMDB XML 原文，媒体类型为 `application/xml`。支持大小写和补零前的五位编号。 |
| `GET /kegg` | KEGG 版本、导入时间和各表条目数。 |
| `GET /kegg/compounds?q=glucose&offset=0&limit=50` | 支持分页的化合物搜索，`limit` 最大 200。省略 `q` 时列出条目。 |
| `GET /kegg/compounds?q=C6H12O6&match=formula` | 按分子式匹配。还支持 `match=exact_mass`、`match=mol_weight` 和整串关键词 `match=nop`。 |
| `GET /kegg/compounds/C00031` | 单个化合物的详情与关联。其他集合见下方。 |
| `GET /kegg/compounds/C00031/links/pathways` | 该化合物关联的通路。 |
| `GET /kegg/pathways/map00010/image` | 通路原图，媒体类型为 `image/png`。 |
| `GET /kegg/brite/br08001/tree` | BRITE 完整层级树。 |

KEGG 集合包括 `compounds`、`reactions`、`pathways`、`brite`。集合路径使用相同的分页和关键词查询规则。

无效的资源参数返回 `400` 或 `422`，找不到条目或文件返回 `404`。参考库或数据目录尚未就绪时返回 `503`。`422` 的 `detail` 是参数校验列表，其他上述错误的 `detail` 是字符串。
