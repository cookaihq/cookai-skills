## SOPS 与 age 操作指引

### 检查已有文件

- `.sops.yaml` 的首条匹配规则用于创建密文或运行 `updatekeys`。解密现有文件依靠文件内的接收者和完整性信息。
- 用 `sops filestatus config/dev.env` 判断该路径是否包含 SOPS 加密元数据。输出 `"encrypted": true` 后，再按请求检查能否完成解密。路径和格式以项目为准，无法按后缀识别时显式传 `--input-type`。
- 已有包装命令时，核对它实际注入的变量与应用的读取入口。只检查解密访问仍须看命令退出码；固定返回成功的子进程不能证明应用读到了配置。最终用项目正常启动或配置加载入口运行 [应用探针](#验证)，并让缺值和错误值失败。

原生 PowerShell 的静默解密与退出码检查如下。

```powershell
sops decrypt 'config/dev.env' > $null
$decryptExitCode = $LASTEXITCODE
if ($decryptExitCode -ne 0) { throw "dev decryption failed (exit $decryptExitCode)" }
```

Bash 下可以用条件直接判定退出码。

```bash
if sops decrypt config/dev.env > /dev/null; then
  printf '%s\n' 'dev decryption OK'
else
  printf '%s\n' 'dev decryption failed' >&2
  exit 1
fi
```

排障时只报告可验证的密钥来源、路径和状态；可用 `age-keygen -y` 从指定身份文件推导公钥。解密成功未必说明使用了指定身份，默认路径和多来源行为见 [age 身份来源](sops-notes.md#age-身份来源)。检查生产隔离时，在隔离进程分别只提供生产身份和有效的开发身份，验证前者成功、后者失败。

### 初始化仓库

1. 查清 `.sops.yaml`、实际配置文件、应用读取入口、Git 忽略规则和已有密钥来源。工具缺失时按系统从官方来源安装并验证所需子命令。Windows 选对应 CPU 架构的发布包，macOS 可用 Homebrew，Linux 和 WSL 可用发行版包或官方二进制。[SOPS 安装](https://getsops.io/docs/installation/) · [age 发布](https://github.com/FiloSottile/age/releases)
2. 与项目负责人确定开发、生产各自由哪些设备或进程解密，以及恢复身份采用跨项目共用、项目专用还是按环境隔离。生产身份独立于开发身份。优先复用获准的公钥；需要新身份时，使用 `age-keygen -o <新身份文件>` 写到已确定且不存在的私有路径，`age-keygen -y <身份文件>` 取得公钥。私钥留在项目和 Git 外，或按生产部署方案单独交付；恢复私钥另行保管并在隔离环境验证。具体文件路径和密钥范围以项目决定为准。
3. 混合普通配置的 dotenv 文件先列出全部敏感键。下面仅把 `test_key` 列为敏感键，`LOG_LEVEL` 保持可读；新增敏感键时须同步扩展 `encrypted_regex`。专供凭据的文件或现有约定可以采用全值加密，不套用此字段规则。按实际路径和公钥改写下面的公开规则；`config/dev.env`、`deploy/prod.env` 只是示例，生产配置可以位于项目自己的 `deploy/`。已有规则按范围及顺序合并，窄规则放在通用规则之前。

```yaml
creation_rules:
  - path_regex: '^config[/\\]dev\.env$'
    age: 'age1WINDOWS_DEV,age1MAC_DEV,age1DEV_RECOVERY'
    encrypted_regex: '^(test_key)$'
  - path_regex: '^deploy[/\\]prod\.env$'
    age: 'age1PROD,age1PROD_RECOVERY'
    encrypted_regex: '^(test_key)$'
```

逗号分隔的公钥各自能独立解密同一个开发密文。生产示例使用单独身份和单独恢复身份；若项目明确选择共用恢复身份，可在相应规则中使用同一公钥。规则与密文可通过 Git 分发，私钥须从各自获准的来源取得。

4. 先用合成值验证。以下命令在测试项目根目录运行，`config/` 已存在，目标文件尚未创建；真实值通过获准的输入文件或 stdin 传递，避免出现在命令参数、聊天和日志中。Bash 示例：

```bash
printf '%s\n' 'test_key=synthetic-value' 'LOG_LEVEL=info' |
  sops --config .sops.yaml encrypt --input-type dotenv --output-type dotenv \
    --filename-override config/dev.env --output config/dev.env
```

原生 PowerShell 示例先确认 `tmp/sops-setup/` 已被 Git 忽略，再创建仅供本次测试的 UTF-8、LF 输入，退出时清理。直接把 PowerShell 字符串管道传给原生 SOPS 会使用 CRLF；SOPS 3.13.3 的 dotenv 解析可能把 `\r` 留在值中，导致应用读取错误。

```powershell
if (Test-Path -LiteralPath 'config/dev.env') { throw 'config/dev.env already exists' }
git check-ignore -q -- 'tmp/sops-setup/'
if ($LASTEXITCODE -ne 0) { throw 'tmp/sops-setup/ must be Git ignored' }
$inputDir = Join-Path (Get-Location).Path 'tmp/sops-setup'
New-Item -ItemType Directory -Path $inputDir -Force | Out-Null
$inputFile = Join-Path $inputDir ([guid]::NewGuid().ToString('N') + '.env')
try {
  [IO.File]::WriteAllText($inputFile, "test_key=synthetic-value`nLOG_LEVEL=info`n", [Text.UTF8Encoding]::new($false))
  sops --config .sops.yaml encrypt --input-type dotenv --output-type dotenv `
    --filename-override 'config/dev.env' --output 'config/dev.env' $inputFile
  if ($LASTEXITCODE -ne 0) { throw "dev encryption failed (exit $LASTEXITCODE)" }
} finally {
  Remove-Item -LiteralPath $inputFile -ErrorAction SilentlyContinue
}
```

`--filename-override` 用目标路径选中规则。生成后检查 `test_key` 是 `ENC[...]`，`LOG_LEVEL` 保持可读；按生产文件实际规则另行验证。写入新目标前检查它不存在，出现并发创建或已有密文时改用项目更新入口。已有明文文件先核对迁移范围和 Git 历史，再处理获准的文件。

5. 按 [验证](#验证) 核对密文、独立身份与应用读取。待跟踪内容仅包含公开规则和预期密文；私钥、临时明文及生产部署身份须留在获准来源。生产机实际解密时，可以使用在该项目 `deploy/` 下单独交付、被 Git 忽略的私钥文件；只有 CI 负责解密时，才把生产身份放入该平台 Secret。两种交付方式按实际执行方选择。

### 多设备与恢复

1. 新设备加入时，先核对它的公钥、目标环境和现有密文的接收者。将公钥加入每条实际受影响的规则，用仍能解密对应文件的身份执行 `updatekeys`；再提交公开规则和更新后的密文。新设备从 Git 取得两者后，只提供自己的私钥验证每个目标文件。规则变更本身不会改动旧密文。
2. 恢复身份可跨项目复用，也可按项目或环境隔离；由用户确定覆盖面和保管来源。恢复公钥须在失去普通身份前加入目标规则，并对已有文件执行 `updatekeys`。在隔离环境只提供恢复私钥，确认它能解密预期的每个文件；私钥保存在项目与 Git 外。
3. 旧设备全部不可用时，用已纳入目标密文的恢复身份执行接收者更新，并在新设备验证。若没有任何身份能解密旧密文，增加一个新公钥不能恢复旧值；须从其他获准来源重建配置，必要时轮换业务凭证，历史密文仍按原接收者保护。

### 更新接收者与轮换

1. 列出受影响文件、它们实际使用的接收者和拟修改的规则。确认对每个文件有仍可用的解密身份。保存原规则及密文副本以便恢复，并记录原有未提交改动。
2. 调整 `.sops.yaml` 后对匹配文件运行 `sops --config .sops.yaml updatekeys config/dev.env`。当前任务已明确授权该接收者变更时可使用 `--yes`。新增身份先验证可用，再移除旧身份。若步骤中断，按每个文件的实际接收者核对后接续。
3. `updatekeys` 更新数据密钥的接收者包装。如需重建数据密钥，在移除旧接收者后，以仍有权限的身份运行 `sops rotate --in-place config/dev.env`，并再次做静默解密。若需验证撤权，在隔离进程仅提供已撤销的身份测试当前密文。
4. 如果旧私钥已泄漏，轮换它曾有权限解开的业务凭证。已有 Git 历史中的密文仍可被旧私钥解开。

### 验证

1. 用 `filestatus` 和文件检查分别确认 SOPS 元数据、预期敏感键为密文、允许公开的键仍可读。检查 Git 待提交内容，确认没有私钥、明文输入和解密输出。
2. 在隔离环境中分别只提供每把授权身份，静默解密对应文件；开发身份对生产文件应失败。隔离环境须排除其他可能被 SOPS 读取的 age 来源，见 [age 身份来源](sops-notes.md#age-身份来源)。仅报告结果和退出码。
3. 用合成 `test_key` 经项目正常的配置入口启动应用，让应用自己的配置读取路径断言取到预期值。再用缺少该键和错误值的合成输入运行同一入口，两次均须失败。若项目没有可运行的应用入口，将这项记为未验证，不能用 `process.exit(0)` 或单纯解密成功代替；探针不打印值。
4. 在实际部署执行方验证生产身份来源。生产机的独立私钥文件应被 Git 忽略；CI Secret 只在 CI 实际解密时配置。记录已验收的平台、入口和剩余未验项。

流程参考了独立的密钥作用域和项目包装命令的做法。参数与技术说明以 SOPS 和 age 为准。[using-sops](https://github.com/jssblck/agents/tree/e1294cd9041643344c849e88d7fa5a2342f11a3b/skills/using-sops) · [SOPS 文档](https://getsops.io/docs/) · [age 文档](https://age-encryption.org/)
