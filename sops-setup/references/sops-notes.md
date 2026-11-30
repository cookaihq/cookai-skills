## SOPS 与 age 行为参考

这里记录会影响接入、排障和部署的 SOPS 3.13.3 行为。操作步骤见 [操作指引](setup.md)。

### age 身份来源

SOPS 可从 `SOPS_AGE_KEY`、`SOPS_AGE_KEY_FILE`、已配置的 `SOPS_AGE_KEY_CMD`、用户默认文件及可用的 SSH 身份读取身份。`SOPS_AGE_KEY` 可含多行身份；设置 `SOPS_AGE_KEY_FILE` 不会自动禁用其他来源。解密成功本身不能说明用了哪把私钥。验证一把身份的访问范围时，在只提供该身份的隔离环境中执行正反例，并核对 SSH 来源。[SOPS age 实现](https://github.com/getsops/sops/blob/v3.13.3/age/keysource.go)

通过 Claude Code 网页版云环境的 **Environment variables** 设置 `SOPS_AGE_KEY` 时，会话里的命令可以读取该变量。SOPS 直接解析变量的值，无需生成私钥文件。`SOPS_AGE_KEY_FILE` 指向容器里须另行提供的文件。Anthropic 的公开文档只描述配置入口和变量注入行为，未给出平台保存配置的服务器路径。[Claude Code 云环境文档](https://code.claude.com/docs/en/cloud-environments#set-environment-variables) · [SOPS age 实现](https://github.com/getsops/sops/blob/v3.13.3/age/keysource.go)

Windows PowerShell 7.7 的合成测试中，`[Environment]::SetEnvironmentVariable('SOPS_AGE_KEY_CMD', $null, 'Process')` 留下了空值变量，SOPS 3.13.3 在解密时因此触发 panic；使用 `Remove-Item Env:SOPS_AGE_KEY_CMD` 完全移除后可正常解密。隔离身份时应移除不使用的来源变量，而非把它们设为空串。

| 原生 SOPS 运行环境 | 默认 age 身份文件 |
| --- | --- |
| Windows | `%APPDATA%\sops\age\keys.txt` |
| macOS | `~/Library/Application Support/sops/age/keys.txt` |
| Linux 或 WSL | `~/.config/sops/age/keys.txt` |

macOS、Linux 和 WSL 设置了非空 `XDG_CONFIG_HOME` 时，默认文件位于其下的 `sops/age/keys.txt`。WSL 使用发行版内的用户配置。先确认 SOPS 进程实际运行在哪个环境，再判断默认路径。

### 规则、接收者与恢复

- 创建密文只需接收者公钥。SOPS 按目标路径采用 `.sops.yaml` 第一条匹配规则；通过 stdin 加密时用 `--filename-override` 指定目标路径。多个 age 公钥放在同一规则的逗号分隔列表，SOPS 会为同一个数据密钥分别包装。[SOPS 配置规则](https://getsops.io/docs/#using-sops-yaml-conf-to-select-kms-pgp-and-age-for-new-files)
- 解密依靠现有密文中的接收者和完整性信息。修改规则后，现有密文仍需 `updatekeys`。恢复公钥也必须在失去普通身份之前纳入规则和密文；只保留恢复私钥而没有对应密文接收者，不能解密旧文件。
- 编辑已有密文前先确认能解密。项目使用多密钥组或门限时，按该文件的接收者和门限提供身份。
- `updatekeys` 改变数据密钥的接收者包装；需要重建数据密钥时再执行 `rotate`。历史 Git 提交中的旧密文仍可被当时有权的私钥解开。撤销已泄漏身份时，还须处理曾暴露的业务凭证。

### 混合 dotenv 配置

- dotenv 的值按字符串处理。创建规则中的 `encrypted_regex` 只加密匹配的键名，未列入的值仍是公开配置；增加新的敏感字段时同步更新规则并检查已有密文。`test_key` 和 `LOG_LEVEL` 的示例见 [初始化仓库](setup.md#初始化仓库)。
- 直接使用 `sops set` 时，键路径是 JSON 路径，例如 `["test_key"]`，新值是 JSON 字符串。SOPS 3.13.3 支持 `--value-stdin` 与 `--value-file`，真实值应通过受控输入传递，避免落在命令参数中。
- dotenv 注释可能被加密为 `#ENC[...]` 行，键名通常可见。审阅 Git diff 时应核对改变了哪些密文值、`sops_lastmodified` 和 `sops_mac`；轮换数据密钥会改变更多密文行。[SOPS dotenv 存储](https://github.com/getsops/sops/blob/v3.13.3/stores/dotenv/store.go)

### 应用进程与部署

`sops exec-env` 在 POSIX 上经 `/bin/sh -c`，在原生 Windows 上经 `cmd.exe /C` 启动命令，并把解密值加入继承的进程环境。`--pristine` 会清除原有环境；应用所需的其他变量须另行提供。若项目有自己的包装入口，先核对它的格式、脱敏、退出码与信号转发行为，再用实际应用入口验证配置读取。[SOPS exec 实现](https://github.com/getsops/sops/tree/v3.13.3/cmd/sops/subcommand/exec)

包装命令将 dotenv 解密成 JSON 时，直接把明文交给负责注入的进程。核对应用收到的业务配置与继承的 age 身份变量，并确认退出码和停止信号能传回调用方。

生产私钥交给实际执行解密的生产进程所在环境。生产机可以从项目 `deploy/` 下单独交付且被 Git 忽略的私钥文件读取；实际由 CI 解密时才使用该平台的 Secret。部署文件、CI Secret 和项目仓库是不同的保存位置，不能互相当作已完成交付。

托管开发环境须核对凭证在哪个阶段可用，只提供该环境需要的身份。容器若在运行时解密，需要 SOPS、目标密文及对应身份；若构建时解密，通过构建系统的 Secret 挂载提供身份。`NEXT_PUBLIC_*` 一类面向客户端的值可能进入公开构建产物。
