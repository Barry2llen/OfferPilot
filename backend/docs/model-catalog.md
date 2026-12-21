# Models.dev 模型目录

在「设置 → 模型配置」里新建连接。「供应商」列表同时提供内置供应商和自定义协议。选择内置供应商后，应用会填入协议和可编辑的地址。核对地区、地址后填写密钥。选择自定义协议时，可以手动填写地址和名称。

点「供应商」右侧的展开图标，可以按英文名 A–Z 浏览内置供应商和自定义协议。输入中英文名称、别名或域名可筛选结果。选中供应商会填入当前表单，按 Esc 可返回并保留草稿。

保存后点击「添加模型」，在「模型 ID」下拉框里按名称或 ID 搜索，或直接输入中转站的模型 ID。点右侧展开图标可查看当前目录的所有模型，比较发布日期、输入类型、上下文、工具调用、推理能力和参考价。方向键选择候选，Enter 填入，Esc 收起。关闭弹窗会保留未保存的输入。没有可用目录时仍可手动输入。

下拉框、弹窗和搜索结果均按 Models.dev 的 `release_date` 从新到旧排列。同日发布的模型优先显示未弃用项。只提供月份时，排在该月已知具体日期的模型之后。日期缺失或无效时排在列表末尾。

「显示名称」可选。例如可以将 `Team/Chat:pilot` 显示为「简历助手」。聊天、简历、岗位分析和高级设置中的模型选择器优先使用显示名称，留空时显示模型 ID。聊天等页面的搜索支持显示名称和原始 ID。

## 预设与实际连接

| 平台 | Models.dev 目录 ID | OfferPilot 连接类型 |
| --- | --- | --- |
| OpenAI | `openai` | OpenAI |
| Anthropic | `anthropic` | Anthropic |
| Google Gemini | `google` | Google |
| DeepSeek | `deepseek` | DeepSeek |
| 阿里云百炼 | `alibaba-cn`、`alibaba` | OpenAI Compatible |
| 月之暗面 | `moonshotai-cn`、`moonshotai` | OpenAI Compatible |
| 智谱 | `zhipuai`、`zai` | OpenAI Compatible |
| 硅基流动 | `siliconflow-cn`、`siliconflow` | OpenAI Compatible |
| OpenRouter | `openrouter` | OpenAI Compatible |

双入口平台依次列出中国区、国际区。两地的账号、密钥和模型列表可能不同。预设地址由应用维护，支持改为专属域名或自定义网关。下载的目录不能更改连接地址或密钥。

后端按请求实际使用的地址识别内置供应商。例如，DeepSeek 的官方根地址和 `/v1` 都对应 DeepSeek。若 OpenAI 连接未填地址，环境变量 `OPENAI_API_BASE` 或 `OPENAI_BASE_URL` 指向公司网关，应用会将它显示为自定义连接。内置地址只提供对应供应商的模型，手动输入的 ID 不受目录限制。

自定义网关可以展开「默认模型目录」更换搜索范围，原地址、协议和密钥都会保留。例如，网关使用 OpenRouter 目录时，在「供应商」列表中选择 OpenRouter 仍会填入官方地址。手动修改地址或切换供应商会清空表单中已输入的密钥。若已保存密钥，换地址或协议后需输入新密钥或勾选清空原密钥才能保存。

内置供应商的图标来自 [Lobe Icons](https://github.com/lobehub/lobe-icons) 的 `@lobehub/icons-static-svg` 1.107.0，随前端离线分发并保留[许可文件](../../frontend/public/provider-icons/LICENSE.txt)。

例如，选择百炼中国区后把地址改为公司网关，保存时目录选择会保留。下次添加模型仍能搜索百炼。在模型表单里切换「本次搜索目录」只影响这次浏览。到「编辑供应商」可以更换默认目录或选择「手动输入」清除偏好。清除后重启仍保持为空。

模型 ID 可以包含大小写字母、斜杠或冒号。即使目录有标准模型名，调用仍使用保存的原始 ID，例如 `Team/Chat:pilot`。目录条目按供应商和请求 ID 精确匹配。修改为未知别名后，界面会收起不再匹配的参考信息。

## 能力与价格

[Models.dev v1 字段说明](https://github.com/anomalyco/models.dev#api-reference)定义了模态、上下文、输入输出上限、工具调用、推理和价格。缺失值表示未知，区别于明确不支持或零价。参考价格的单位是美元／百万 token，保留上游提供的缓存、推理和分档价格。实际可用模型、能力和费用以当前服务为准。

## 上下文容量

后端按字段确定共享窗口、独立输入上限和最大输出。手动设置优先，其次是 `model_context_windows` 中的共享窗口，再使用有效的供应商探测结果。仍缺失的字段会从当前 Models.dev 快照补齐。点击「容量详情」可查看各项来源。

查找时使用实际连接对应的内置供应商和完整模型 ID，区分大小写、地区和版本后缀。显示名称、别名和自定义网关的搜索偏好不参与匹配。例如，把百炼的地址改成公司网关后仍可搜索百炼模型，网关的容量需要单独设置。

目录中的 `context` 按输入和输出共享的总窗口计算，`input_limit` 和 `output_limit` 分别限制输入和输出。零值和缺失值不作上限。没有可用窗口时，使用 `context_compaction.default_max_context_tokens` 保守估算，默认 128,000。独立输入上限仍然生效。

自动或手动更新目录后，下次查询模型、准备聊天或摘要请求时会使用新快照。更新不会改写模型配置、图片开关或供应商探测记录。若新上限低于已设置的输出长度，需在模型设置里调整输出参数。

## 离线运行和更新

后端启动时依次读取运行目录的 `current.json`、`previous.json` 和随版本提供的只读快照。全都不可读时，预设地址和手填流程仍可使用。在「设置 → 高级 → Models.dev 模型目录」中可以查看最近检查日期并点击「更新目录」立即重试。

只希望手动更新时，将下方默认配置中的 `auto_update` 改成 `false` 并重启后端。其他配置项校验失败并回退到默认值时，仍保留有效的 `model_catalog` 设置。目录配置本身无效时，启动会报告校验错误。

```yaml
model_catalog:
  auto_update: true
  cache_dir: "./data/model-catalog"
```

后端在上次成功检查满 24 小时后通过 HTTPS 请求 [Models.dev 数据接口](https://models.dev/api.json)。启动时已经到期就后台检查，失败后等待一小时再试。手动刷新可随时发起，与后台检查共用正在进行的下载。请求使用上游 ETag，不发送模型密钥、简历或聊天内容。

下载上限为 32 MiB。更新只保留上表的目录，校验各目录、模型 ID 和字段类型。临时文件写入并回读校验通过后才原子替换。内容变更时保留上一份有效缓存。上游返回 304 时保留模型数据和版本，更新检查时间。缓存属于该后端实例，桌面版默认写在 `~/.offerpilot/data/model-catalog`。

## 接口与升级

- `GET /model-catalog` 从本地返回来源、计价单位、规范化数据的 SHA-256 版本、获取和检查时间、预设及模型。用 `?provider_id=alibaba-cn` 限定目录。无效的 `provider_id` 返回 HTTP 422，`detail` 为包含 `type`、`loc` 和 `msg` 的错误数组。没有有效快照时 `version` 为 `null`，模型列表为空。
- `POST /model-catalog/refresh` 成功时返回当前目录。代理初始化、下载、格式或写入失败时返回本地化的 HTTP 503，继续提供原目录。自动检查遇到这些错误会在一小时后重试。
- 供应商摘要的只读字段 `builtin_provider_id` 表示实际连接匹配的预设，自定义连接返回 `null`。模型选择中内嵌的供应商摘要还会考虑该模型的请求参数。环境变量中的地址和密钥不会通过该字段返回。
- 本地快照格式 v2 保留 `release_date`，支持 `YYYY-MM-DD` 和 `YYYY-MM`。读取 v1 缓存时按供应商和模型 ID 从内置快照补齐日期，并在下次检查时重新下载完整目录。
- SQLite 和 PostgreSQL 在启动时为 `tb_model_provider` 补上可空的 `catalog_provider_id`。已有连接默认留空。对 `PUT /model-providers/{provider_name}` 发送 `{"catalog_provider_id":"alibaba-cn"}` 保存偏好，发送 `{"catalog_provider_id":null}` 清除。省略该字段保留原值。未选择目录时响应省略此字段，旧客户端可以继续使用。单独切换目录保留容量缓存。
- 启动时也会为 `tb_model_selection` 添加可空的 `display_name` 列。创建模型可发送 `{"provider_name":"gateway","model_name":"Team/Chat:pilot","display_name":"简历助手"}`。显示名称最多 255 个字符，保存时去除首尾空白。`PUT /model-selections/{selection_id}` 省略该字段时保留原值，发送 `null` 或空白字符串可清除。模型唯一性、容量匹配和实际请求仍使用连接与原始模型 ID。

## 更新随版本分发的快照

在 `backend/` 运行以下命令。正常运行和打包无需重新下载。

```sh
uv run --frozen python -m scripts.update_model_catalog
uv run --frozen pytest tests/unit/test_model_catalog.py tests/unit/test_packaging_entry.py
```

检查 [models.dev.json](../model_catalog/models.dev.json) 的来源、获取时间、版本和模型变动，随快照保留 [MIT 许可](../model_catalog/LICENSE)。新增平台时同步检查连接协议、地区映射和双语名称。打包后的 `--self-check` 离线检查目录和许可文件。
