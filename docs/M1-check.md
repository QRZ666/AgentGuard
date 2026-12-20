# 2026-12-20 版本追踪验证记录

macOS，CPython 3.12.16，使用自建 inventory 副本。复现步骤见 [README](../README.md)。演示用 --quiet 2 缩短静默时间。正式默认值为 30 秒，另有受控时钟测试。

## 实际演示摘录

```diff
 inventory  S1 → S2
 修改 SKILL.md
-库存数量为 3。交付前必须校验报告。
+库存数量为 4。交付前必须校验报告。
```

S1 为初始基准。S2 和 S3 由后台进程捕获，批次 1 为 S1 → S3，净差异为空。仅修改时间戳没有新增记录。两个不同文件内容共占 240 字节。演示结束后停止了本次服务。

## 自动化证据

[测试源码](../tests/test_tracking.py) 12 个测试通过。下表按 PRD 条款单独判定。

| 验收 | 证据 | 状态 |
| --- | --- | --- |
| T01 | test_history、test_auto 覆盖重复登记、单字符、脚本保存与自动捕获。尚无人工编辑器实际保存记录 | 部分 |
| T02 | test_exclusions、test_overlap 验证模拟密钥、缓存、时间戳、链接与存储边界 | 通过 |
| T03 | test_batch_clock 验证第 29 秒未封存、第 30 秒封存。实际演示核对中间版本 | 通过 |
| T04 | test_moves、test_auto 验证原子替换、增加、移动与删除 | 通过 |
| T05 | test_auto 验证停服后补扫。当前轮询实现没有事件队列，尚未演练队列溢出 | 部分 |
| T06 | test_baseline 验证基准保持与双向对比。模型测试跑完后基准保持待联调 | 部分 |
| T07 | test_expiry、test_quota、test_pause_resume 验证回收、基准保护、暂停与增容恢复 | 通过 |
| T08 | test_root_missing_and_untrack、test_crash_recovery 验证根目录不可达、异常退出、取消追踪 | 通过 |

## 首个客户端能力核对

本机 codex-cli 0.172.0。只运行帮助和本机协议定义生成命令，未导入用户会话，未调用远程模型。复核方式为 codex exec --help 和 codex app-server generate-json-schema --out 后接空的临时目录。

| 能力 | 本轮证据 | 结论 |
| --- | --- | --- |
| 加载审计 Skill | 有 SkillsListParams 与 SkillsListResponse 定义 | 审计包尚未创建，加载待验 |
| 调用只读命令 | 从本开发会话运行本地 history 和 diff 成功 | 终端可用，Skill 内调用待验 |
| 授权事件 | exec 提供 JSONL 开关。ItemCompletedNotification 定义里包含 commandExecution、fileChange、mcpToolCall 等事件类型 | 存在候选接口，真实记录的授权、完整性和覆盖范围尚未验证 |
| 绑定执行版本 | 本轮没有取得任务与目标摘要的绑定证据 | UNKNOWN。不得以当前磁盘版本代替历史版本 |

上述证据不能通过 C07。下一轮仅用虚构任务检查真实适配接口，若需手动导入要注明。


## 2026-12-20 事件监听更新

macOS 单项目短时测试，使用 15 秒空闲阈值。第 3、6、9、12 秒采样，常驻内存 26720 KiB，CPU 显示值均为 0.0%。第 17 秒复核进程已结束。短时采样不代表长期均值，未覆盖五分钟全量核对时段。默认值为 600 秒。

新增未变文件摘要复用和空闲退出测试。当前 17 项自动化测试通过。历史 T05 对应的轮询说明属于旧版本记录，事件溢出专项测试仍待验证。
