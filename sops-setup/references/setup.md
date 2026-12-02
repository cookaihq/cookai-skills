## SOPS 与 age 操作指引

### 确定密文文件名

新建密文或改名时先完成本节。发现项目的命名来源且对话中尚无用户对候选名称的选择时，本轮只调查和报告。以命名确认问题结束本轮，收到选择后再写密文及相关文件。

1. 将原文件名追加小写 `.enc` 作为默认方案，例如 `config/dev.env` 对应 `config/dev.env.enc`。一致的后缀便于识别密文和维护 `.gitignore`。只检查、恢复、更新接收者或轮换已有密文时，使用已知的实际密文路径。
2. 核对覆盖目标文件的 Agent 规则及其引用、相关项目文档、项目后缀配置、`.sops.yaml` 的 `path_regex`，以及项目脚本实际使用的路径。记录每处适用要求的文件路径、可定位的行号、覆盖范围和实际命名。把规则匹配条件和脚本依赖也纳入评估，尤其是使用默认名时需要调整的引用。
3. 需要用户选择时，优先推荐默认 `.enc`，说明统一后缀便于维护 `.gitignore`。列出每个方案的完整路径、适用范围、文件路径和可定位的行号。后缀来自进程时写明变量名。说明各方案需要配套调整的 `.sops.yaml`、`.gitignore` 或脚本，以及实际限制。续跑时核对用户实际选择了哪个方案。用户已明确指定或确认适用的命名时，报告来源并按该决定执行。没有项目命名来源且用户未指定名称时，使用默认方案。
4. 按最终确认的路径核对 `.sops.yaml` 选中的规则和 Git 忽略结果。直接用 SOPS 加密时，将该路径传给 `--filename-override` 和 `--output`，按配置内容指定 `--input-type` 和 `--output-type`。使用项目包装命令时，核对它实际生成的路径符合所选方案。

#### 可选的后缀配置

项目根目录的 `.env.sops-setup` 可以设置 `SOPS_SETUP_CIPHERTEXT_SUFFIX=.sops.env`。该值追加在原文件名后，例如 `config/dev.env.sops.env`。项目文档中的完整文件名可作为单独候选，例如 `config/dev-secrets.sops.env`。

按进程变量、目标 Git 根目录的 `.env.sops-setup`、`.env.local`、`.env` 的顺序读取同名键。仅在用户明确启用个人配置时，再读 `~/.config/sops-setup/.env`。dotenv 文件按字面解析，同一文件中取最后一次赋值，缺项或空值继续查下一层。只报告该项和命中来源。值须以 `.` 开头，能追加成同目录下另一个有效文件名。发现文件不可读或值无效时，指出具体来源，请用户确认可用的命名。

### 检查已有文件

- `.sops.yaml` 的首条匹配规则用于创建密文或运行 `updatekeys`。解密现有文件依靠文件内的接收者和完整性信息。
- 用 `sops filestatus --input-type dotenv config/dev.env.enc` 判断密文是否包含 SOPS 加密元数据。输出 `"encrypted": true` 后，再按请求检查能否完成解密。路径和格式以项目为准。使用 `.enc` 后缀时，按内容格式显式传 `--input-type`，有输出格式参数的子命令同时指定 `--output-type`。
- 已有包装命令时，核对它实际注入的变量与应用的读取入口。只检查解密访问仍须看命令退出码；固定返回成功的子进程不能证明应用读到了配置。最终用项目正常启动或配置加载入口运行 [应用探针](#验证)，并让缺值和错误值失败。

原生 PowerShell 的静默解密与退出码检查如下。

```powershell
sops decrypt --input-type dotenv --output-type dotenv 'config/dev.env.enc' > $null
$decryptExitCode = $LASTEXITCODE
if ($decryptExitCode -ne 0) { throw "dev decryption failed (exit $decryptExitCode)" }
```

Bash 下可以用条件直接判定退出码。

```bash
if sops decrypt --input-type dotenv --output-type dotenv config/dev.env.enc > /dev/null; then
  printf '%s\n' 'dev decryption OK'
else
  printf '%s\n' 'dev decryption failed' >&2
  exit 1
fi
```

排障时只报告可验证的密钥来源、路径和状态；可用 `age-keygen -y` 从指定身份文件推导公钥。解密成功未必说明使用了指定身份，默认路径和多来源行为见 [age 身份来源](sops-notes.md#age-身份来源)。检查生产隔离时，在隔离进程分别只提供生产身份和有效的开发身份，验证前者成功、后者失败。

### 发现配置与敏感字段

1. 从已有 `.sops.yaml`、配置说明、`.env.example` 等样例、应用实际读取配置的代码和部署声明查找证据。把样例中的字段与实际加载的文件和环境对应起来，记录字段用途和来源。先查最相关的项目文件，再检查项目引用的本地配置路径。对可能含真实凭据的文件，在本地提取键名或结构元数据，工具输出只包含路径、键名和公开的引用信息。
2. 从用途判断要加密的字段，例如用于数据库认证的连接串、API 令牌、签名密钥或部署配置通过 Secret 引入的字段。对混合 dotenv 推荐按字段加密。对项目明确专供凭据的文件或已有全值加密约定，沿用对应做法。对名称含糊的字段，结合读取方和部署声明判断。证据仍不足时，指出待核实的用途。
3. 按环境列出普通配置和密文路径、所需 `.gitignore` 改动、建议加密的字段名和保留可读的字段。按[选择 age 接收者](#选择-age-接收者)列出拟用公钥、私钥来源状态和依据。没有可靠候选时，说明已查的来源和缺少的信息。按[初始化的执行授权](../SKILL.md#初始化的执行授权)提交建议或继续已获授权的操作。

### 选择 age 接收者

1. 新建密文时，按目标使用用户已指定的接收者或项目实际生效的接收者规则。公钥即可加密，本机缺少对应私钥时报告解密验证的状态。操作已有密文时，按其实际接收者验证，确需变更则走[更新接收者与轮换](#更新接收者与轮换)。
2. 首次为没有接收者的配置选择默认方案时，检查本机 SOPS 的默认身份文件和用户配置的全局 age 来源。找到一把明确可用或已指定为默认且符合目标访问范围的全局私钥时，复用它的公钥。文件来源可用 `age-keygen -y <身份文件>` 导出公钥。私钥留在原处，只报告公钥、来源和状态。多个候选无明确默认，或全局身份无法满足既定访问范围时，请用户选择。路径取决于 SOPS 的实际运行环境。见 [age 身份来源](sops-notes.md#age-身份来源)。
3. 没有可用接收者时，请用户选择提供现有公钥或新建专用身份。涉及新建时，按[新建 age 私钥前确认](../SKILL.md#新建-age-私钥前确认)确定每把私钥覆盖的环境、解密方和保存位置，再对已确认且不存在的路径运行 `age-keygen -o <新身份文件>` 或等效的包装命令。私钥保存在项目和 Git 外，或按已确认的生产部署方案交付。恢复私钥单独保管和验证。
4. 续跑时，逐项核对原授权、目标路径和已有产物。已能确认是本次授权生成的文件，从文件导出公钥并接续剩余步骤。发现来源不明的同名文件时，先确认身份再继续。若尚有环境范围或共用方式待选，先取得该项答复。

### 配置路径与 Git 忽略规则

1. 为每份含凭证的普通配置使用[已确定的密文路径](#确定密文文件名)。保留应用和其他 Skill 已读取的普通配置路径，如 `config/dev.env` 和 `deploy/prod.env`。首次拉取或换机时，配置准备步骤将密文恢复到原普通配置路径。直接用 SOPS 恢复时，先确认目标尚无本地文件并完成下面的忽略与索引检查，再解密到该路径。
2. 在写入含凭证的普通配置、解密输出或仓内私钥前，先检查项目可提交的 `.gitignore` 规则，按父目录与已有规则区分写法，同时保留其他文件原有的忽略效果：
   - **父目录未被忽略且无泛忽略规则命中密文**：直接忽略明文与仓内私钥（例如 `/config/dev.env` 和 `/deploy/prod.env`），不添加多余的 `!` 放行规则；密文和 `.sops.yaml` 保持可跟踪。
   - **父目录已被忽略，或已有泛忽略规则命中密文**：默认优先按统一密文后缀做通配放行（默认 `.enc` 或已确认的项目后缀），避免为每层目录和每个密文文件逐条堆砌 `!`。例如整目录被忽略（如 `/.credentials/` 或 `/.credentials/**`）时，将目录规则改写为匹配目录内容的通配形式并按后缀放行：

     ```gitignore
     /.credentials/**
     !/.credentials/**/
     !/.credentials/**/*.enc
     ```

     若该父目录下存在体积很大或层级很深的无关子树（如缓存或依赖目录），可收窄到密文所在的最小配置子树：先放行到达该子树的目录路径，再使用该子树的目录与后缀通配（例如 `!/.credentials/maintenance/`、`!/.credentials/maintenance/**/` 与 `!/.credentials/maintenance/**/*.enc`）。父目录未被忽略、仅存在命中密文的泛忽略规则（如 `*.env*` 或 `config/*.enc`）时，在对应配置范围按统一密文后缀放行（如 `!config/**/*.enc`），同时保持明文与其他文件继续被忽略。
   - **例外：仅在以下情况使用逐级/逐文件精确 `!` 白名单**：
     - 同目录或子树中可能存在同名后缀但不应提交的文件（例如非 SOPS 的 `.enc` 文件）；
     - 选定的密文路径没有统一密文后缀；
     - 项目已有规则明确要求逐文件显式登记。
3. 从项目根目录对每个路径分别用 `git check-ignore -v --no-index -- <项目相对路径>` 查规则来源，用 `git check-ignore -q --no-index -- <项目相对路径>` 验证结果。明文和仓内私钥应由项目 `.gitignore` 忽略（退出 0），密文和 `.sops.yaml` 应可跟踪（退出 1）。凡是改写了父目录忽略规则或放宽泛忽略规则的，额外抽查该目录下其他非密文路径，确认原有忽略效果未失效（退出 0）。再用 `git --literal-pathspecs ls-files -- <项目相对路径>` 确认明文和仓内私钥未被跟踪。发现已跟踪的文件时，报告路径及历史暴露情况，按获准的迁移范围从索引移除并保留本地文件。索引仍有明文或私钥时，报告此项未完成。

### 初始化仓库

先按[初始化的执行授权](../SKILL.md#初始化的执行授权)核对本次获准的环境和目标。需要确定新的密文路径时，先完成[命名调查与确认](#确定密文文件名)，再执行以下步骤。

1. 查清 `.sops.yaml`、实际配置文件、应用读取入口、Git 忽略规则和已有密钥来源。工具缺失时按系统从官方来源安装并验证所需子命令。Windows 选对应 CPU 架构的发布包，macOS 可用 Homebrew，Linux 和 WSL 可用发行版包或官方二进制。[SOPS 安装](https://getsops.io/docs/installation/) · [age 发布](https://github.com/FiloSottile/age/releases)
2. 按[选择 age 接收者](#选择-age-接收者)确定各环境的接收者和实际解密方。涉及恢复身份时，按[多设备与恢复](#多设备与恢复)确定覆盖面和保管来源。
3. 按[配置路径与 Git 忽略规则](#配置路径与-git-忽略规则)核对目标文件并补齐 `.gitignore`。
4. 混合普通配置的 dotenv 文件先列出全部敏感键。下面仅把 `test_key` 列为敏感键，`LOG_LEVEL` 保持可读。新增敏感键时同步扩展 `encrypted_regex`。专供凭据的文件或现有约定可以采用全值加密。按实际密文路径和公钥改写下面的公开规则。已有规则按范围及顺序合并，窄规则放在通用规则之前。

```yaml
creation_rules:
  - path_regex: '^config[/\\]dev\.env\.enc$'
    age: 'age1GLOBAL'
    encrypted_regex: '^(test_key)$'
  - path_regex: '^deploy[/\\]prod\.env\.enc$'
    age: 'age1GLOBAL'
    encrypted_regex: '^(test_key)$'
```

`age1GLOBAL` 代表本例中复用的全局 age 公钥。用户选择按环境隔离时，在各条规则中写入该环境的公钥。规则列出多个逗号分隔的 age 公钥时，每把公钥对应的私钥均可独立解密该规则生成的密文。规则与密文可通过 Git 分发，私钥须从各自获准的来源取得。

5. 先用合成值验证。以下命令在测试项目根目录运行，`config/` 已存在，密文尚未创建。真实值通过获准的输入文件或 stdin 传递，避免出现在命令参数、聊天和日志中。Bash 示例使用合成输入写入 `config/dev.env.enc`。

```bash
printf '%s\n' 'test_key=synthetic-value' 'LOG_LEVEL=info' |
  sops --config .sops.yaml encrypt --input-type dotenv --output-type dotenv \
    --filename-override config/dev.env.enc --output config/dev.env.enc
```

原生 PowerShell 示例先确认 `tmp/sops-setup/` 已被 Git 忽略，再创建仅供本次测试的 UTF-8、LF 输入，退出时清理。直接把 PowerShell 字符串管道传给原生 SOPS 会使用 CRLF；SOPS 3.13.3 的 dotenv 解析可能把 `\r` 留在值中，导致应用读取错误。

```powershell
if (Test-Path -LiteralPath 'config/dev.env.enc') { throw 'config/dev.env.enc already exists' }
git check-ignore -q -- 'tmp/sops-setup/'
if ($LASTEXITCODE -ne 0) { throw 'tmp/sops-setup/ must be Git ignored' }
$inputDir = Join-Path (Get-Location).Path 'tmp/sops-setup'
New-Item -ItemType Directory -Path $inputDir -Force | Out-Null
$inputFile = Join-Path $inputDir ([guid]::NewGuid().ToString('N') + '.env')
try {
  [IO.File]::WriteAllText($inputFile, "test_key=synthetic-value`nLOG_LEVEL=info`n", [Text.UTF8Encoding]::new($false))
  sops --config .sops.yaml encrypt --input-type dotenv --output-type dotenv `
    --filename-override 'config/dev.env.enc' --output 'config/dev.env.enc' $inputFile
  if ($LASTEXITCODE -ne 0) { throw "dev encryption failed (exit $LASTEXITCODE)" }
} finally {
  Remove-Item -LiteralPath $inputFile -ErrorAction SilentlyContinue
}
```

`--filename-override` 用目标路径选中规则。生成后检查 `test_key` 是 `ENC[...]`，`LOG_LEVEL` 保持可读；按生产文件实际规则另行验证。写入新目标前检查它不存在，出现并发创建或已有密文时改用项目更新入口。已有明文文件先核对迁移范围和 Git 历史，再处理获准的文件。

6. 按 [验证](#验证) 核对密文、独立身份与应用读取。接入的 Git 变更包括 `.gitignore` 补充项、公开规则和预期密文。私钥、临时明文及生产部署身份须留在获准来源。生产机实际解密时，按已授权的部署身份和交付方式准备，例如使用该项目 `deploy/` 下单独交付、被 Git 忽略的部署私钥文件。由 CI 负责解密时，才把生产身份放入该平台 Secret。

### 多设备与恢复

1. 新设备加入时，先核对它的公钥、目标环境和现有密文的接收者。将公钥加入每条实际受影响的规则，用仍能解密对应文件的身份执行 `updatekeys`；再提交公开规则和更新后的密文。新设备从 Git 取得两者后，只提供自己的私钥验证每个目标文件。规则变更本身不会改动旧密文。
2. 恢复身份可跨项目复用，也可按项目或环境隔离；由用户确定覆盖面和保管来源。恢复公钥须在失去普通身份前加入目标规则，并对已有文件执行 `updatekeys`。在隔离环境只提供恢复私钥，确认它能解密预期的每个文件；私钥保存在项目与 Git 外。
3. 旧设备全部不可用时，用已纳入目标密文的恢复身份执行接收者更新，并在新设备验证。若没有任何身份能解密旧密文，增加一个新公钥不能恢复旧值；须从其他获准来源重建配置，必要时轮换业务凭证，历史密文仍按原接收者保护。

### 更新接收者与轮换

1. 列出受影响文件、它们实际使用的接收者和拟修改的规则。确认对每个文件有仍可用的解密身份。保存原规则及密文副本以便恢复，并记录原有未提交改动。
2. 调整 `.sops.yaml` 后对匹配文件运行 `sops --config .sops.yaml updatekeys --input-type dotenv config/dev.env.enc`。当前任务已明确授权该接收者变更时可使用 `--yes`。新增身份先验证可用，再移除旧身份。若步骤中断，按每个文件的实际接收者核对后接续。
3. `updatekeys` 更新数据密钥的接收者包装。如需重建数据密钥，在移除旧接收者后，以仍有权限的身份运行 `sops rotate --in-place --input-type dotenv --output-type dotenv config/dev.env.enc`，并再次做静默解密。若需验证撤权，在隔离进程仅提供已撤销的身份测试当前密文。
4. 如果旧私钥已泄漏，轮换它曾有权限解开的业务凭证。已有 Git 历史中的密文仍可被旧私钥解开。

### 验证

1. 用 `filestatus` 和文件检查分别确认 SOPS 元数据、预期敏感键为密文、允许公开的键仍可读。核对 [Git 忽略规则与索引](#配置路径与-git-忽略规则)，确认只有预期的公开规则、忽略规则和密文进入接入变更；改写父目录忽略规则时确认同目录下其他非密文路径仍被忽略。
2. 在隔离环境中分别只提供每把授权身份，静默解密它覆盖的文件。测试和正式环境隔离时，双向验证各环境的专用身份解密另一环境失败。共用身份覆盖两套环境时，用它验证两套文件均可解密。隔离环境须排除其他可能被 SOPS 读取的 age 来源，见 [age 身份来源](sops-notes.md#age-身份来源)。仅报告结果和退出码。
3. 用合成 `test_key` 经项目正常的配置入口启动应用，让应用自己的配置读取路径断言取到预期值。再用缺少该键和错误值的合成输入运行同一入口，两次均须失败。若项目没有可运行的应用入口，将这项记为未验证，不能用 `process.exit(0)` 或单纯解密成功代替；探针不打印值。
4. 在实际部署执行方验证生产身份来源。若使用项目内的部署私钥文件，核对其已被 Git 忽略；CI Secret 只在 CI 实际解密时配置。记录已验收的平台、入口和剩余未验项。

流程参考了独立的密钥作用域和项目包装命令的做法。参数与技术说明以 SOPS 和 age 为准。[using-sops](https://github.com/jssblck/agents/tree/e1294cd9041643344c849e88d7fa5a2342f11a3b/skills/using-sops) · [SOPS 文档](https://getsops.io/docs/) · [age 文档](https://age-encryption.org/)
