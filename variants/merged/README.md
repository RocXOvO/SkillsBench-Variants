# 变体合集与版本复现

[仓库首页](../../README.md) · [按 ID 查差异](variants.csv) · [汇总](summary.json) · [去重版 Release](https://github.com/RocXOvO/SkillsBench-Variants/releases/tag/variants-merged-v1) · [原始 Release](https://github.com/RocXOvO/SkillsBench-Variants/releases/tag/variant-datasets-20261011)

## 1. 按用途选择目录

在仓库根目录运行 [merge_variants.py](../infra/tools/merge_variants.py)。使用 Python 3.9 或更高版本，文件系统需要支持 POSIX 权限。目录名由 `--output` 指定，必须尚不存在。

| 用途 | 参数 | 输出位置（示例） | 任务数 |
|---|---|---|---:|
| 选新实验的候选任务 | 默认或 `--view merged` | `merged/tasks/<ID>/` | 242 |
| 复现 CoEvoSkills、SPARK、SkillEvolver 的任务来源 | `--view 222` | `batch222/tasks/<ID>/` | 222 |
| 复现 Generic、SkillLearn、Trace、SkillRevise 的任务来源 | `--view 233` | `batch233/tasks/<ID>/` | 233 |
| 查同名任务的两个版本 | `--view both` | `both/222/tasks/<ID>/` 和 `both/233/tasks/<ID>/` | 455 |

SPARK、CoEvoSkills 原结果各含 221 项，历史排除的音频 P3 仍在源任务包中。恢复任务不会重跑实验。向求解器提供输入时，应隔离 private grader、测试及参考解。部署补充的核查范围为 233 批，详见[部署文档](../infra/README.md#下载和还原)。

```sh
# 下载、还原并验证 242 项。已下载的冻结包会复用
python3 variants/infra/tools/merge_variants.py --output merged

# 以后可对未改动的目录离线复核
python3 variants/infra/tools/merge_variants.py --output merged --verify

# 复现某一批，或在两个单独目录中保留批次差异
python3 variants/infra/tools/merge_variants.py --view 222 --output batch222
python3 variants/infra/tools/merge_variants.py --view 233 --output batch233
python3 variants/infra/tools/merge_variants.py --view both --output both

# 只还原一个有内容差异的 ID 的两个版本
python3 variants/infra/tools/merge_variants.py --view both --id 3d-scan-calc--p1--dev-401 --output comparison
```

只运行需要的命令即可。`--id` 减少写入的文件，首次仍需下载并读取完整的 222 基础包。复核时沿用恢复时相同的 `--view` 和 `--id`。脚本核对路径、文件大小、SHA-256、权限，拒绝额外文件和符号链接。每份任务拥有独立的文件副本，修改一个任务不会改动另一个。

## 2. 理解合并规则

两批共 455 条记录，按完整的 `variant_id` 合并为 **242 个 ID**，来自 84 个原任务，其中 P1 有 84 项、P2 有 74 项、P3 有 84 项。默认优先选取已有部署资料的 233 批，按整个任务目录选择，保留 222 批独有的 9 项。选择过程不读取实验分数。

| CSV 的 status | ID 数 | 两批对比 | 默认批次 |
|---|---:|---|---|
| `identical` | 143 | 路径、字节、权限都一致 | 233 |
| `mode` | 10 | 只有文件权限不同 | 233 |
| `content` | 60 | 路径或文件内容有变化，可能另有权限变化 | 233 |
| `only-222` | 9 | 仅见于 222 | 222 |
| `only-233` | 20 | 仅见于 233 | 233 |

[variants.csv](variants.csv) 的 `merged_batch` 给出默认来源。`content_paths_changed` 统计增加、删除或内容发生变化的路径数。`modes_changed` 统计共同路径的权限差异数。单批独有项的两列留空。两批共同使用的 ID 仍需比对 `tree_222` 与 `tree_233` 才能确认任务文件版本一致。

[catalog.json](catalog.json) 的 `ids[ID][批次]` 指向 `trees` 内的目录摘要。每个目录按相对路径记录 SHA-256、字节数和权限整数。两批共 312 种含权限的目录版本，25,174 个文件位置对应 4,949 份不同文件内容。还原范围是冻结清单所列的任务文件。归档层的说明和导出元数据保留在原始 Release，文件属主、时间戳和硬链接关系不参与复现。

## 3. 传输和离线使用

工具调用原有的 [download.py](../infra/tools/download.py) 校验并拼接 222 批的 41 个分卷，复用其中 4,711 份内容。增量 ZIP 只含 233 批新增的 238 份内容，按 SHA-256 命名。**单独解压这个 ZIP 无法得到任务目录。** 从零获取两批任务共下载 5.54 GB，原两包合计 11.55 GB。只选 222 批可跳过增量。默认合集恢复后约 12.54 GB，同时恢复两个批次约 23.87 GB。含下载缓存建议分别预留 20 GB 或 32 GB。

```sh
# 联网机下载到指定缓存。中断后可重跑
python3 variants/infra/tools/merge_variants.py --cache downloads --download-only

# 将仓库与 downloads 一同带到离线机后执行
python3 variants/infra/tools/merge_variants.py --cache downloads --offline --view both --output restored
python3 variants/infra/tools/merge_variants.py --view both --output restored --verify
```

若已有 `variant-tasks-222-20261011.tar.gz`，可用 `--cache` 指向其所在目录。脚本校验已有文件后复用。若需要两份原始压缩包、镜像或部署资料，请参阅[原有下载流程](../infra/README.md#下载和还原)。

## 4. 维护与核验

[summary.json](summary.json) 固定源归档、两份清单、目录索引、CSV 和增量包的 SHA-256。Release 附有 `SHA256SUMS-merged`，可在下载全部附件后运行 `shasum -a 256 -c SHA256SUMS-merged`。在仓库根目录运行以下检查无需网络或任务包。

```sh
python3 variants/infra/tools/test_merge_variants.py
```

维护者可从原始资料再生成索引与增量。将原始 Release 的 `MANIFEST-222.json`、`MANIFEST-233.json` 和已拼接的 `variant-tasks-233-20261010.tar.gz` 放入新建的 `rebuild/` 目录，执行以下命令。

```sh
python3 variants/infra/tools/merge_variants.py --rebuild --cache rebuild
cmp variants/merged/catalog.json rebuild/catalog.json
cmp variants/merged/variants.csv rebuild/variants.csv
```

重建文件只写入指定目录。v1 使用 Python 3.10 和 zlib 1.2.11。不同压缩库版本可能产生不同的 ZIP 字节流，重建工具会按原始清单验证每份增量内容。正式发布前还需用原始 222 包和增量恢复两批，复核 25,174 个文件。
