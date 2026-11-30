## SOPS 与 age 行为参考

这里记录 SOPS 3.13.3 中会影响接入、排障和部署的行为。配置步骤见 [操作指引](setup.md)。

### SOPS 会尝试多个 age 身份来源

SOPS 可以从 `SOPS_AGE_KEY`、`SOPS_AGE_KEY_FILE`、项目已配置的 `SOPS_AGE_KEY_CMD` 以及用户默认密钥文件读取身份。`SOPS_AGE_KEY` 可以包含多行身份。给某次命令指定 `SOPS_AGE_KEY_FILE` 后，其他来源仍可参与解密。要验证某把开发或生产钥匙的访问范围，在只提供目标身份的隔离环境中运行正反两次检查。分别记录可读取的来源和实际解密结果。[SOPS age 实现](https://github.com/getsops/sops/blob/v3.13.3/age/keysource.go)

| 原生 SOPS 运行环境 | 默认 age 身份文件 |
| --- | --- |
| Windows | `%APPDATA%\sops\age\keys.txt` |
| macOS | `~/Library/Application Support/sops/age/keys.txt` |
| Linux 或 WSL | `~/.config/sops/age/keys.txt` |

在 macOS、Linux 和 WSL 上，非空的 `XDG_CONFIG_HOME` 将默认文件定位到该目录下的 `sops/age/keys.txt`。WSL 使用发行版内的用户配置。

### 创建规则与现有密文的接收者

- 用 age 加密新文件只需公钥。SOPS 以目标路径匹配 `.sops.yaml` 中的规则，采用第一条匹配规则。通过 stdin 加密时，用 `--filename-override` 指定将来的目标路径。
- 解密、编辑和更新值读取已有文件中的接收者及完整性信息。即使只新增一个键，也要先能解密该文件，并由 SOPS 更新其完整性校验。如果项目有多密钥组或门限，按文件实际配置提供所需身份。
- 修改 `.sops.yaml` 后，用 `updatekeys` 把接收者变化写进对应密文。需要重建数据密钥时再执行 `rotate`。历史提交中的密文仍使用当时的接收者和密钥。

[SOPS 官方文档](https://getsops.io/docs/) · [SOPS 配置规则实现](https://github.com/getsops/sops/blob/v3.13.3/config/config.go)

### dotenv 的值、注释和 Git diff

- dotenv 的值按字符串处理。直接使用 `sops set` 时，路径使用 JSON 键路径，例如 `["KEY"]`，新值使用 JSON 字符串。v3.13.3 支持 `--value-stdin` 和 `--value-file`，可让真实值避开命令参数。使用项目前先核对包装命令对引号、换行和特殊字符的处理。
- dotenv 注释可以加密为带 `#ENC[...]` 的行。正常加密时键名仍可见，审阅 Git diff 通常能看到哪些密文值发生了变化，以及 `sops_lastmodified` 和 `sops_mac` 的更新。轮换数据密钥时，更多密文行会变化。
- 将 dotenv 解密为 JSON 会得到键值对象，便于可信的启动程序按字段注入环境。JSON 含有明文，直接交给该进程并关闭对这段数据的日志输出。

[dotenv 存储实现](https://github.com/getsops/sops/blob/v3.13.3/stores/dotenv/store.go) · [SOPS CLI 参数](https://github.com/getsops/sops/blob/v3.13.3/cmd/sops/main.go)

### 把配置交给应用进程

`sops exec-env` 在 POSIX 上通过 `/bin/sh -c` 启动命令，在原生 Windows 上通过 `cmd.exe /C` 启动。默认会继承当前环境，再加入解密的值。依赖监督进程或容器停止行为时，验证应用是否收到退出信号，以及调用方能否取得应用的退出码。启用 `--pristine` 会清除子进程的继承环境，应用依赖的变量需按实际启动配置提供。[SOPS 进程实现](https://github.com/getsops/sops/tree/v3.13.3/cmd/sops/subcommand/exec)

上游项目使用包装命令解密为 JSON，直接启动应用、转发信号、回传退出码，并移除传给 SOPS 的 age 身份变量。接入已有仓库时以实际包装命令为准。按应用需要传递业务配置，同时核对它收到的环境里是否仍有 `SOPS_AGE_KEY`、`SOPS_AGE_KEY_FILE` 或 `SOPS_AGE_KEY_CMD`。[上游笔记](https://github.com/jssblck/agents/blob/e1294cd9041643344c849e88d7fa5a2342f11a3b/skills/using-sops/references/sops-notes.md)

### 云环境和容器

- 在 Codex Cloud 等托管环境中，按当前平台文档核对凭证在哪个阶段可用，并在实际执行解密的阶段检查。开发 Agent 使用只能解密开发文件的身份。个人身份和生产身份按各自授权的运行环境交付。日志脱敏可以减少误输出，密钥的访问范围仍由接收者和运行环境决定。
- 容器运行时若要解密，需要 SOPS、对应密文和所用的启动入口。仅在创建密文或更新接收者时才需要匹配的创建规则。若构建步骤确实需要解密，通过构建系统的 Secret 挂载提供身份。Next.js 的 `NEXT_PUBLIC_*` 供客户端使用，构建时可能进入客户端产物。
