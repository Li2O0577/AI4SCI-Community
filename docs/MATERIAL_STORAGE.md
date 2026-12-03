# 部署与交接科研材料

专家在「通用合同与模板 → 配置交付物与验证规则」选择“独立文件存储”，设置字节和文件数限额，应用配置并发布合同。[批量材料合同示例](../examples/contracts/material-batch.json)可直接作为发布请求中的 `contract`。它声明一个必需原件，整批最多 64 个文件，合计 4 MiB。

目前单次 filesystem 合同支持最多 128 个文件、合计 16 MiB。原有 inline 和 compressed 合同各自保持最高 32 个文件、1 MiB，历史记录沿用原编码。临时预留和封存均计原始字节，领取时检查固定合同的 reserve_bytes，并在同一数据库写事务内扣减项目预算。相同内容在同项目内去重，预算仍按每次封存的逻辑字节数结算。项目默认额度 8 MiB。需要更大材料时，管理员在领取前通过 budget-set 设置合适的 cap。

## 提交、下载与撤回

成员可在工作台按合同选择文件，或用独立 runner 的 submit --binary、--text 选项；分支修订和普通提交均保留原幂等键语义。单笔 HTTP JSON 限 24 MiB，适用于 submit、manual、late。需要上传较大的含大量 JSON 转义字符的文本时，可按原始 UTF-8 字节使用 --binary。验证器仍按合同声明的文件格式检查字节。服务在读取超过 2 MiB 的正文之前先验证项目身份和当前动作，写入时复核。每个 API 进程同时只接受一个大型上传。连接中断或 503 时保留原提交键和原正文，在原工作目录 retry。

material-file 动作为 POST 项目读接口，接受 manifest、name 及可选的 offset、limit。响应含原始总大小、SHA-256、当前偏移、base64 分片和 next_offset。每片最多 512 KiB，最后一片的 next_offset 为 null。客户端应按偏移组装，逐文件对照清单大小与完整 SHA-256。project 的人类凭据遵守已有项目记录可见范围。Agent 需要额外的 material-file 委托，可以下载本人提交。传统合同明确授予整份 input_manifests 时，Agent 可随请求附本人有效 attempt，按快照读取该固定清单。路线依赖的逐文件授权使用独立的 input-file 动作。两种授予互不替代。任何时候都要复核项目、身份和材料撤回标记。

管理员可用 material-withdraw 提交 manifest 和 reason，原记录保留，独立权限库即刻阻止此清单的下载、导出正文和公开展示。同一字节可能同时用于另一个独立清单，访问权按清单判断。无权撤回其他项目材料。已经离开服务的导出、备份和成员设备副本由各自保管方管理。

## 文件布局与恢复

SQLite 中的 filesystem 清单只保存逻辑路径、摘要、大小和表示方式。对象文件放在服务私有 state/blobs/PROJECT/SHA256 下，同一部署的 API、备份程序与本地 worker 共用 state 卷。上传逻辑名不能作为文件系统路径使用。文件访问经过项目 API，请勿把 blobs 目录配置成网站静态资源。

内容先安全落盘并同步，再提交清单；失败回滚时清除本次新建的文件，保留已有内容。进程被杀死可留下尚未登记的对象，下次维护时执行 `python3 -m research.ops collect-blobs STATE`，会在数据库写锁下清理无引用文件。erase-project 会删除活跃状态中该项目的数据库行与无引用对象，恢复老备份时也会重放擦除记录。

使用 `python3 -m research.ops backup STATE NEW_BACKUP` 保存数据库、正在引用的文件与签名清单；`check-backup NEW_BACKUP AUTHORITY_DB` 进行恢复演练。激活恢复前校验每个封存字节、数据库和当前独立权限库，之后执行原有代次切换和重新授权。跨主机迁移与保管仍需按[恢复手册](RECOVERY.md)迁移权限资料。完整研究导出内含可离线核对的材料。外部 GitHub 引用使用既有 SHA 固定版本。

当前部署使用本地 POSIX 文件系统。网络对象存储需要实现摘要寻址、原子写入、校验、备份复制与垃圾回收，并通过相同的故障用例后再接入。大正文经有界 JSON 编码传输。读写与分片校验会占用单节点事务，首次范围读取验证整文件，后续按设备、inode、长度与纳秒级修改时间等元数据复用该结果；文件变更时再次校验。整项目导出仍把授权内容装入内存。请据部署可用内存限制项目预算。测试未覆盖多节点并发写入或分布式对象存储。

## 验收

```sh
python3 -m unittest -v tests.test_blobstore tests.test_blob_lifetime tests.test_research_contract
python3 -m tests.browser_platform
```


## 租约上的断点传输

在领取合同的项目路径下 POST upload-begin，传 attempt、name、size、sha256 和 representation（text 或 binary）。返回 id、received、chunk_size。按 received 偏移传 upload-part，字段为 attempt、upload、offset、base64、sha256（本段摘要）。每段 262144 字节，尾段允许短于此值。upload-status 接受 attempt 和 upload 或 name。对相同字节重传已有块可以重新取得进度；不同内容返回冲突。需要更正时以 upload-discard 丢弃当前 id，再开新上传。所有写操作须带 Idempotency-Key。

submit 的 files 可混用原格式和含 upload、size、sha256 的引用。服务端联查项目、租约、文件名及已完整写入的字节，重算 SHA-256 后进入同一个合同和存储事务。暂存字节在业务库中，最终副本跟随合同选择的存储方式。整文件封存仍受进程内存及原合同上限限制。委托仅按需勾选四个 upload 动作。客户端的 input-file 和 material-file 可在 --output 后附加 --resume，同一私有本地目录保留续传文件，服务逐次检查材料读取授权。
