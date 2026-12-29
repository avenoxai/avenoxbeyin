"""Secret assignments: `NAME=value`, `Name: value`, setx and set -x, with quotes and Markdown backticks.

A value is masked whole or the text is left as written, and Jev's send gate refuses exactly the
texts that hold a value. Synthetic credentials and offline transports only.
"""
import itertools
import json
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

from v3_secret_stored_values_test import SecretCase
from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python, unhurried_advisor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
from beyin_v3_secrets import redact

VALUE = 'abcd1234efgh5678ijkl'
SECRET = 'Xy7kL9amN2pQ4zR8'
INNER = 'Xy7#kL9a`mN2$pQ4!'
QUERY = 'how do we deploy the quartz site'
NAMES = ('TYPESAFE_API_KEY', 'OPENAI_API_KEY', 'MY_SECRET', 'DB_PASSWORD')
SECRET_NAMES = (
    *NAMES, 'SERVICE_V2_ACCESS_TOKEN', 'CI_TOKEN', 'DB_PASSWD', '_API_KEY', '_SERVICE_API_KEY', 'my_service_api_key',
    'APP_API_KEY', 'api_key', 'api-key', 'API KEY', 'access_token', 'token', 'secret', 'password', 'passwd',
    'AWS_SECRET_ACCESS_KEY', 'SECRET_KEY', 'DJANGO_SECRET_KEY', 'secretKey', 'aws_secret_access_key', 'PRIVATE_KEY',
    'WALLET_PRIVATE_KEY', 'SPLUNK_TOKEN', 'PAD_TOKEN_SECRET', 'MY_EOS_TOKEN_PASSWORD',
    # Rails signs and encrypts sessions with it; unlike SECRET_KEY_ID it is the secret itself.
    'SECRET_KEY_BASE', 'secret_key_base', 'secretKeyBase',
)
OTHER_NAMES = (
    'PUBLIC_API_KEY_NAME', 'API_KEY_COUNT', 'MY_SECRET_NAME', 'DB_PASSWORD_FILE', 'OPENAI_API_KEY_ID',
    'TOKENIZER_MODEL', 'API_KEYBOARD', 'MYSECRET', 'DBPASSWORD', 'PUBLIC_KEY', 'SERVICE_URL', '123_API_KEY',
    'SECRET_KEY_ID', 'FOREIGN_KEY', 'SECRET_KEY_BASENAME',
)

# (text, the text after redaction)
MASKED = (
    # A default beside the variable, or a value that only looks like one.
    (f'password: ${{DB_PASSWORD:-{VALUE}}}', '[REDACTED]'), (f'password=${{X}}{VALUE}', '[REDACTED]'),
    (f'apiKey: process.env.API_KEY||"{VALUE}"', '[REDACTED]'), ('password=$ecretPw99x', '[REDACTED]'),
    (f'token = os.getenv("TOKEN") or "{VALUE}"', f'[REDACTED] or "{VALUE}"'),
    (f'token = os.getenv("TOKEN", "{VALUE}")', f'[REDACTED], "{VALUE}")'),
    (f'token = os.environ["TOKEN"] if ci else "{VALUE}"', f'[REDACTED] if ci else "{VALUE}"'),
    (f'token = os.environ["TOKEN"] + "{VALUE}"', f'[REDACTED] + "{VALUE}"'),
    (f'password: ${{DB_PASSWORD}} | default("{VALUE}")', f'[REDACTED] | default("{VALUE}")'),
    ('parola: $ECRET_2026', '[REDACTED]'), ('password="$P4_SS_W0RD"', '[REDACTED]'), ('parola: $AB_CD2026', '[REDACTED]'),
    ('parola: ${Zq7Xw9Kt2Lm4}', '[REDACTED]'), ('parola: $(Zq7Xw9Kt2Lm4)', '[REDACTED]'),
    ('parola: env.Zq7Xw9Kt2Lm4', '[REDACTED]'), ('parola: env["Zq7Xw9Kt2Lm4"]', '[REDACTED]'),
    ('password=$UMMER2026', '[REDACTED]'), ('Şifre: $ABCDEFGH1', '[REDACTED]'),
    (f'const token = process.env.TOKEN! + "{VALUE}"', f'const [REDACTED] + "{VALUE}"'),
    (f'token = process.env.TOKEN ?? "{VALUE}"', f'[REDACTED] ?? "{VALUE}"'), ('password=%P4_SS_W0RD%', '[REDACTED]'),
    ('password: {{Zq7Xw9Kt2Lm4}}', '[REDACTED]'), (f'password: ${{DB_PASSWORD:-{VALUE}}}', '[REDACTED]'),
    ('parola: Zq7Xw9Kt2Lm4, ""', '[REDACTED], ""'), ('password: $UMMER2026 or ""', '[REDACTED] or ""'),
    ('postgres://app:$UMMER2026@db/app', 'postgres://[REDACTED]@db/app'),
    ('postgres://app:${Zq7Xw9Kt2Lm4}@db/app', 'postgres://[REDACTED]@db/app'),
    (f'postgres://app:${{DB_PASSWORD}}{VALUE}@db/app', 'postgres://[REDACTED]@db/app'),
    # A key behind the empty default, on the same line or on the next one.
    (f'api_key = os.getenv("API_KEY", "") or "{VALUE}"', f'[REDACTED], "") or "{VALUE}"'),
    (f'password=os.getenv("DB_PASSWORD", None) or "{VALUE}"', f'[REDACTED], None) or "{VALUE}"'),
    (f'const token = process.env.BOT_TOKEN || "" || `{VALUE}`;', f'const [REDACTED] || "" || `{VALUE}`;'),
    (f"'password' => env('DB_PASSWORD', '') ?: '{VALUE}',", f"[REDACTED], '') ?: '{VALUE}',"),
    (f'const token = process.env.BOT_TOKEN || ""\n  || "{VALUE}"', f'const [REDACTED] || ""\n  || "{VALUE}"'),
    (f'password: ENV.fetch("DB_PASSWORD") {{ "{VALUE}" }}', f'[REDACTED] {{ "{VALUE}" }}'),
    (f'token = os.getenv("BOT_TOKEN", "")  # eski: {VALUE}', f'[REDACTED], "")  # eski: {VALUE}'),
    (f"Authorization: Token {VALUE}", "[REDACTED]"), (f"glpat-{VALUE}", "[REDACTED]"),
    (f"API_KEY=`{VALUE}`", "[REDACTED]"), (f"API_KEY: `{VALUE}` sonra", "[REDACTED] sonra"),
    (f"export API_KEY=`{VALUE}`", "export [REDACTED]"),
    (f"```bash\nexport OPENAI_API_KEY=`{VALUE}`\n```", "```bash\nexport [REDACTED]\n```"),
    (f"API_KEY=`{VALUE}`.", "[REDACTED]."), (f"PASSWORD: `{VALUE}`; next", "[REDACTED]; next"),
    (f"secret=`{VALUE}`)", "[REDACTED])"), (f"API_KEY=`\"{VALUE}\"`", "[REDACTED]"),
    (f"API_KEY=``{VALUE}``", "[REDACTED]"), (f"- `OPENAI_API_KEY=`{VALUE}``", "- `[REDACTED]`"),
    (f"`API_KEY={VALUE}`", "`[REDACTED]`"), (f"API_KEY=`{VALUE}", "[REDACTED]"),
    (f"API_KEY=`{VALUE}\r\nsonra`", "[REDACTED]\r\nsonra`"),
    (f"API_KEY=`{VALUE}` ve TOKEN=`{VALUE}x`", "[REDACTED] ve [REDACTED]"),
    # Markdown writes a value that holds a backtick inside a longer run of them.
    (f"DB_PASSWORD=``{INNER}``", "[REDACTED]"), (f"API_KEY=``abcdefgh`ijklmnop``", "[REDACTED]"),
    (f"export DB_PASSWORD=``{INNER}`` ve devam", "export [REDACTED] ve devam"),
    (f"password: ``{INNER}``.", "[REDACTED]."), (f"- `OPENAI_API_KEY=``{INNER}```", "- `[REDACTED]`"),
    (f"API_KEY=``{INNER}", "[REDACTED]"), (f"API_KEY=``{INNER}`", "[REDACTED]"),
    (f"API_KEY=``{INNER}\r\nsonra``", "[REDACTED]\r\nsonra``"),
    (f"API_KEY=``a`bcdefgh`` ve TOKEN=``{INNER}``", "[REDACTED] ve [REDACTED]"),
    (f"API_KEY=```{VALUE}```", "[REDACTED]"), ("API_KEY=```Xy7#kL9a`mN2$pQ4!```", "[REDACTED]"),
    ("API_KEY=```Xy7#kL9a``mN2$pQ4!``` ve", "[REDACTED] ve"), ("API_KEY=````Xy7#kL9a```mN2$pQ4!````", "[REDACTED]"),
    ("API key: ```Xy7#kL9a`mN2$pQ4!``` kullan", "[REDACTED] kullan"),
    ("API_KEY=```Xy7#kL9a`mN2$pQ4!`", "[REDACTED]"),
    # A single span that a backtick interrupts, or a closing run
    # glued to more text, goes whole instead of leaving its tail.
    ("API_KEY=`Xy7#kL9a`mN2$pQ4!` sonra", "[REDACTED] sonra"),
    ("API_KEY=`Xy7#kL9a`mN2$pQ4! sonra", "[REDACTED] sonra"), ("API_KEY=``Xy7#kL9a``mN2$pQ4!``", "[REDACTED]"),
    ("password: `Xy7#kL9amN2$pQ4!`'yi sakla", "[REDACTED] sakla"), ("DB_PASSWORD=Xy7#kL9a`mN2$pQ4!", "[REDACTED]"),
    ("export DB_PASSWORD=Xy7#kL9a``mN2$pQ4! ve devam", "export [REDACTED] ve devam"),
    ("- `OPENAI_API_KEY=Xy7#kL9a`mN2$pQ4!`", "- `[REDACTED]`"),
    ("API_KEY: Xy7#kL9a`'mN2$pQ4! sonra", "[REDACTED] sonra"), ("setx API_KEY `Xy7kL9am,N2pQ4zR8`", "[REDACTED]"),
    ("setx API_KEY `Xy7kL9am,N2pQ4zR8`, sonra", "[REDACTED], sonra"),
    ("setx API_KEY Xy7kL9am`N2pQ4zR8", "[REDACTED]"), ("DB_PASSWORD=`Xy7#kL9a,mN2$pQ4!`", "[REDACTED]"),
    # A backtick run that a space, the end, punctuation or a Turkish suffix follows closes the inline
    # code around the assignment and stays outside.
    (f"- `OPENAI_API_KEY={VALUE}`", "- `[REDACTED]`"), (f"`API_KEY={VALUE}`, `TOKEN=x`", "`[REDACTED]`, `TOKEN=x`"),
    ("`API_KEY=abcdefghij`'yi ayarla", "`[REDACTED]`'yi ayarla"),
    ("`API_KEY=abcdefghij`’nin değeri", "`[REDACTED]`’nin değeri"),
    (f"`setx API_KEY {VALUE}` komutu", "`[REDACTED]` komutu"),
    ("`API_KEY=Xy7kL9amN2pQ`'larındaki satır", "`[REDACTED]`'larındaki satır"),
    ("- `SECRET_KEY=Xy7kL9amN2pQ`'ındakileri sil", "- `[REDACTED]`'ındakileri sil"),
    ("`API_KEY=abcdefghij`'ndakilerden geç", "`[REDACTED]`'ndakilerden geç"),
    ("`API_KEY=abcdefghij`'lerindeki ayarla", "`[REDACTED]`'lerindeki ayarla"),
    ('- `OPENAI_API_KEY=Xy7kL9amN2pQ`’larınızdan.', '- `[REDACTED]`’larınızdan.'),
    ("`API_KEY=abcdefghij`'lerinizdekilerden geç", "`[REDACTED]`'lerinizdekilerden geç"),
    ('“`API_KEY=abcdefghij`” dedi', '“`[REDACTED]`” dedi'), ('`API_KEY=Xy7kL9amN2pQ`’', '`[REDACTED]`’'),
    ("`API_KEY=Xy7kL9amN2pQ`'yi…", "`[REDACTED]`'yi…"), ("`API_KEY=Xy7kL9amN2pQ`'yi—", "`[REDACTED]`'yi—"),
    ('`API_KEY=Xy7kL9amN2pQ`’yi”', '`[REDACTED]`’yi”'), ('`API_KEY=Xy7kL9amN2pQ`» dedi', '`[REDACTED]`» dedi'),
    ('`API_KEY=Xy7kL9amN2pQ`… sonra', '`[REDACTED]`… sonra'), ('‘`TOKEN=Xy7kL9amN2pQ`’ yaz', '‘`[REDACTED]`’ yaz'),
    ('API_KEY=`Xy7kL9amN2pQ`” dedi', '[REDACTED]” dedi'), ('token: `Xy7kL9amN2`\ndevam', '[REDACTED]\ndevam'),
    ('token: `Xy7kL9amN2\ndevam', '[REDACTED]\ndevam'),
    # A comma or a semicolon ends an unquoted value and a closing quote ends a quoted one, so the next
    # setting stays readable. A value that holds one of them needs quotes or backticks (known limit).
    ('{"password":"abcdefghij","host":"db.example.com","port":5432}',
     '{[REDACTED],"host":"db.example.com","port":5432}'),
    ("Server=x;Password=abcdefgh;Database=foo;", "Server=x;[REDACTED];Database=foo;"),
    ("token=abcdefgh,mode=fast", "[REDACTED],mode=fast"), ("DB_PASSWORD=Xy7#kL9a,mN2$pQ4!", "[REDACTED],mN2$pQ4!"),
    ("API_KEY: Xy7#kL9a;mN2$pQ4!.", "[REDACTED];mN2$pQ4!."),
    ("setx API_KEY Xy7kL9am;N2pQ4zR8, sonra", "[REDACTED];N2pQ4zR8, sonra"),
    ('password="Xy7#kL9a"mN2$pQ4!', "[REDACTED]mN2$pQ4!"), ("setx API_KEY 'Xy7kL9am'N2pQ4zR8", "[REDACTED]N2pQ4zR8"),
    ('DB_PASSWORD="Xy7#kL9a,mN2$pQ4!"', "[REDACTED]"), ('setx DB_PASSWORD `$Xy7kL9am2 /M', '[REDACTED] /M'),
    ('setx API_KEY `$Xy7kL9am2 && echo ok', '[REDACTED] && echo ok'),
    ('setx API_KEY `Xy7kL9amN2pQ4zR8, sonra', '[REDACTED], sonra'),
    ('setx API_KEY `Xy7kL9am,N2pQ4 x', '[REDACTED] x'),
    # Mixed case, lower case, no underscore or an unclosed span is a value, not the name of a variable.
    (f"API_KEY=`{VALUE.upper()}`", "[REDACTED]"), ("API_KEY=`Abcd1234_EFGH5678`", "[REDACTED]"),
    ("API_KEY=`abcd1234_efgh5678`", "[REDACTED]"), ("TOKEN=`GITHUB_TOKEN_VALUE", "[REDACTED]"),
    ("Token: `OPENAI_API_KEY=sk-abc12345`", "[REDACTED]"), (f"Token: `{SECRET}`", "[REDACTED]"),
    (f"Token: `OPENAI_API_KEY=`{SECRET} devam", "[REDACTED] devam"),
    (f'os.environ["TYPESAFE_API_KEY"] = "{VALUE}"', 'os.environ[[REDACTED]'),
    (f"os.environ['OPENAI_API_KEY']='{VALUE}'", 'os.environ[[REDACTED]'),
    (f'process.env["MY_SECRET"] = "{VALUE}";', 'process.env[[REDACTED];'),
    (f'setx TYPESAFE_API_KEY "{VALUE}"', '[REDACTED]'), (f'setx /M TYPESAFE_API_KEY {VALUE}', '[REDACTED]'),
    (f'SETX OPENAI_API_KEY "{VALUE}" /M', '[REDACTED] /M'),
    (f'[Environment]::SetEnvironmentVariable("TYPESAFE_API_KEY", "{VALUE}", "User")',
     '[Environment]::[REDACTED], "User")'),
    (f"[System.Environment]::SetEnvironmentVariable('DB_PASSWORD','{VALUE}','Machine')",
     "[System.Environment]::[REDACTED],'Machine')"),
    (f'set -gx TYPESAFE_API_KEY "{VALUE}"', '[REDACTED]'), (f'set -Ux MY_SECRET {VALUE}', '[REDACTED]'),
    *((f'https://example.com/?{name}={VALUE}&format=markdown', 'https://example.com/?[REDACTED]&format=markdown')
      for name in (*NAMES, 'secret_key')),
)
KEPT = (
    'TYPESAFE_API_KEY is the variable name.', 'OPENAI_API_KEY=short', 'MY_SECRET="short"',
    'export DB_PASSWORD=""', 'PUBLIC_API_URL=https://example.com/docs',
    'npm_config_registry=https://registry.npmjs.org/',
    # A value that only names a variable: a compose file, a workflow, a shell and the code that reads it.
    'POSTGRES_PASSWORD: ${DB_PASSWORD}', 'password: "$DB_PASSWORD"', '$apiKey = $env:OPENAI_API_KEY',
    'token: ${env:GITHUB_TOKEN}', 'DB_PASSWORD=$(DB_PASSWORD)', 'password = os.environ["DB_PASSWORD"]',
    "api_key = os.environ.get('OPENAI_API_KEY')", 'Client(api_key=os.getenv("OPENAI_API_KEY"))',
    'const apiKey = process.env.OPENAI_API_KEY;\nconst client = 1;', 'Şifre: $DB_PASSWORD (sunucuda)',
    'new OpenAI({ apiKey: process.env.OPENAI_API_KEY! })', 'password: ENV.fetch("DB_PASSWORD")', 'DB_PASSWORD=%DB_PASSWORD%',
    'GITHUB_TOKEN: ${{secrets.GITHUB_TOKEN}}', 'password: {{db_password}}', 'DB_PASSWORD="${DB_PASSWORD:-}"',
    'var apiKey = Environment.GetEnvironmentVariable("API_KEY");', 'token = os.getenv("BOT_TOKEN", "")',
    "const token = process.env.BOT_TOKEN || '';", "'password' => env('DB_PASSWORD', ''),",
    'db(password=os.getenv("DB_PASSWORD", ""), host="db.example.com")', '`token = os.getenv("BOT_TOKEN", "")` boş',
    'token = os.getenv("BOT_TOKEN", "").strip()\nif not token:\n    exit()',
    'token = os.getenv("BOT_TOKEN", "")\nsurum = "a1b2c3d4"',
    'DATABASE_URL=postgres://${DB_USER}:${DB_PASSWORD}@db/app', 'redis://:$REDIS_PASSWORD@cache:6379',
    'f"postgresql://{user}:{password}@{host}/{db}"',
    'secret: $S3_SECRET_KEY', 'password: ${dbPassword}', 'Şifre: ${VERITABANI_SIFRE}', 'password: $MYSQL_ROOT_PWD',
    "Use `SECRET_KEY=` in the example.", "token: `kisa`", "secret = `abc def ghi jkl`",
    "Use `SECRET_KEY` or `API_KEY=` in the example.", "`SECRET_KEY=`\n`NEXT_SETTING_NAME`",
    "Set `API_KEY=`, `TOKEN=` ve `SECRET=` adlari.",
    "TOKEN: `npm run build`", "password: `correct horse battery staple`",
    "TOKEN=`config.secrets.token --flag`", "`KEY=${VAR}`", f"KEY=`{VALUE}`", "TOKEN=```\nnot_a_secret_here\n```",
    # A backtick that a space follows ends a spaced span: prose, not a value with a masked first word.
    "API_KEY=``abcdefgh` ijk``", "API_KEY=`` Xy7#kL9a`mN2 ``", "Token: ``GITHUB_TOKEN``",
    "API_KEY=```abcdefgh` ijk```", "API_KEY=````abcdefgh``` ijk````", "Token: ```GITHUB_TOKEN```",
    # A label line followed by a code fence.
    "## API key:\n```javascript\nconst x = 1\n```",
    "Access token:\n```typescript\nconst t = process.env.TOKEN\n```\nSonraki paragraf",
    "Password:\n```sh-session\n$ ls\n```", "Token: ```javascript",
    "Secret key:\r\n````markdown\r\n```js\r\nx\r\n```\r\n````",
    # Jev scans the JSON form, where a line break is the two characters \n.
    'token: `kisa`\ndevam', 'Password: `abc`\nok', 'API key: `.env`\nbitti',
    'Not: secret: `yok`\n#etiket', 'token: `kisa`\r\n`kod`',
    'Token: `abc`\n`Xy7kL9amN2`', 'API key: ```js\nconst x=1\n```', 'API key: ``ab`c``\nsonra',
    # Docs name the variable that holds a credential.
    "API key: `OPENAI_API_KEY` ortam değişkeninden okunur.",
    "Token: `GITHUB_TOKEN` kullan", "password: `DB_PASSWORD` alanına yaz",
    "Token:\n`GITHUB_TOKEN`", "Token: ``GITHUB_TOKEN``", "Kurulum: Token: `GITHUB_TOKEN` ortam değişkenini ayarla.",
    "Token: `OPENAI_API_KEY=` gerekli", "API key: `OPENAI_API_KEY=` ve `ANTHROPIC_API_KEY=` gerekli",
    # Model code is not a secret.
    'tokenizer.pad_token = tokenizer.eos_token', 'tokenizer.bos_token = "<|begin_of_text|>"',
    "tokenizer.add_special_tokens({'mask_token': '<mask_token>'})",
    '{"sep_token": "<|separator|>", "cls_token": "<|classify|>"}',
    'cls_token=tokenizer.cls_token', 'self.unk_token = tokenizer.unk_token',
    'SSH_PRIVATE_KEY_PATH=/home/user/.ssh/id_ed25519', 'SECRET_KEY=short', 'SECRET_KEY_BASE=short',
    # A space also separates prose words: an unquoted value of a command needs a digit.
    'setx TYPESAFE_API_KEY komutunu kullan', 'set -x GITHUB_TOKEN değişkenini oku',
    'setx TYPESAFE_API_KEY ""', 'setx PATH "%PATH%;C:\\Tools\\bin"',
    'setx TYPESAFE_BASE_URL https://example.com/v1', 'reset -x MY_TOKEN abcdefgh12',
    'set -x\nGITHUB_TOKEN abcdefgh12', f'[token]: https://example.com/{VALUE}',
    '[Environment]::GetEnvironmentVariable("TYPESAFE_API_KEY", "User")', 'x["pad_token"] = tokenizer.eos_token',
)

# The setx rule of 3.17.0, verbatim: what it masked with a backtick in the value stays masked.
_NAME_3_17_0 = (r"(?!(?:pad|eos|bos|unk|sep|cls|mask)_token(?a:(?![a-z0-9_])))"
                r"(?a:(?:[a-z_][a-z0-9_]*_|_)?)"
                r"(?:api[_ -]?key|access[_ -]?token|token|secret(?:[_ -]?access)?[_ -]?key"
                r"|private[_ -]?key|secret|password|passwd)")
SETX_3_17_0_VALUE = re.compile(
    r"""(?i)(?a:(?<![a-z0-9_-]))(?:(?:setx(?:[ \t]+/m)?|set[ \t]+-[a-z]{0,3}x[a-z]{0,3})"""
    r"""[ \t]+["\']?""" + _NAME_3_17_0 + r"""["\']?[ \t]+|setenvironmentvariable\([ \t]*["\']"""
    + _NAME_3_17_0 + r"""["\'][ \t]*,[ \t]*)"""
    r"""(?:\\{0,8}["\']\S{8,}\\{0,8}["\']|(?=[^\s,;]*\d)[^"\'\s,;][^\s,;]{7,})""")
SETX_3_17_0 = (  # text, the value in it
    ('setx API_KEY `Xy7kL9amN2pQ4zR8 devam', 'Xy7kL9amN2pQ4zR8'),
    ('setx API_KEY `Xy7kL9amN2pQ4zR8, sonra', 'Xy7kL9amN2pQ4zR8'),
    ('setx API_KEY `Xy7kL9amN2pQ4zR8. Sonra', 'Xy7kL9amN2pQ4zR8'),
    ("setx API_KEY `Xy7kL9amN2pQ4zR8'yi kullan", 'Xy7kL9amN2pQ4zR8'),
    ('setx API_KEY `Xy7kL9amN2pQ4zR8"', 'Xy7kL9amN2pQ4zR8'), ('setx API_KEY `Xy7kL9amN2pQ4zR8)', 'Xy7kL9amN2pQ4zR8'),
    ('Komut: setx API_KEY `Qw3rTy7uIo9pAs1D ve terminali yeniden aç', 'Qw3rTy7uIo9pAs1D'),
    ('set -x API_KEY `Xy7kL9amN2pQ4zR8 devam', 'Xy7kL9amN2pQ4zR8'),
    ('set -gx GITHUB_TOKEN `Xy7kL9amN2pQ4zR8 devam', 'Xy7kL9amN2pQ4zR8'),
    ('setx DB_PASSWORD `$Xy7kL9am2 /M', '`$Xy7kL9am2'), ('setx /m API_KEY `$Xy7kL9am2 /M', '`$Xy7kL9am2'),
    ('setx API_KEY `$Xy7kL9am2 && echo ok', '`$Xy7kL9am2'), ('setx API_KEY `$ab`$Xy7kL9am2', '`$ab`$Xy7kL9am2'),
    ('setx API_KEY `"Xy7kL9amN2pQ4zR8`"', '`"Xy7kL9amN2pQ4zR8`"'),
    ('setx API_KEY `"Xy7kL9amN2pQ4zR8`" /M', '`"Xy7kL9amN2pQ4zR8`"'),
    ('setx API_KEY Xy7kL9amN2pQ4zR8`$Ab12 /M', 'Xy7kL9amN2pQ4zR8`$Ab12'),
    ('setx API_KEY `#Xy7kL9amN2pQ4zR8 | Out-Null', '`#Xy7kL9amN2pQ4zR8'),
    ('PS> setx DB_PASSWORD `0Xy7kL9amN2pQ4zR8 2>$null', '`0Xy7kL9amN2pQ4zR8'),
    ('[Environment]::SetEnvironmentVariable("API_KEY", `$Xy7kL9am2, "User")', '`$Xy7kL9am2'),
    ('setx API_KEY ```Xy7kL9amN2pQ4zR8` devam', 'Xy7kL9amN2pQ4zR8'),
    ('setx API_KEY ``Xy7kL9amN2pQ4zR8` devam', 'Xy7kL9amN2pQ4zR8'),
    ('setx API_KEY ````Xy7kL9amN2pQ4zR8`` x', 'Xy7kL9amN2pQ4zR8'),
    ('setx API_KEY `kisa`mN2pQ4zR8 /M', 'kisa`mN2pQ4zR8'), ('set -x API_KEY `kisa`mN2pQ4zR8', 'kisa`mN2pQ4zR8'),
    ('setx API_KEY `Xy7kL9`amN2pQ4zR8', 'Xy7kL9`amN2pQ4zR8'),
    ('setx API_KEY `````````````````Xy7kL9amN2pQ4zR8`````````````````', 'Xy7kL9amN2pQ4zR8'),
    ('setx API_KEY Xy7kL9a` x', 'Xy7kL9a'), ('setx API_KEY Ab1cde```` x', 'Ab1cde'),
    ('setx API_KEY Xy7``kL9amN2 x', 'Xy7``kL9amN2'), ("setx API_KEY Xy7kL9amN2`'abcdefgh", "Xy7kL9amN2`'abcdefgh"),
    ('setx API_KEY Xy7kL9am`N2pQ4zR8', 'Xy7kL9am`N2pQ4zR8'), ('setx API_KEY `Xy7kL9am,N2pQ4 x', 'Xy7kL9am,N2pQ4'),
    ('setx API_KEY `Xy7kL9am,N2pQ4zR8`', 'Xy7kL9am,N2pQ4zR8'),
    ('set -x API_KEY `Xy7kL9amN2pQ4zR8\nsonra', 'Xy7kL9amN2pQ4zR8'),
    ('`setx API_KEY Xy7kL9amN2pQ4zR8`', 'Xy7kL9amN2pQ4zR8'),
    ('`setx API_KEY Xy7kL9amN2pQ4zR8` komutu', 'Xy7kL9amN2pQ4zR8'),
    ("`setx API_KEY Xy7kL9amN2pQ4zR8`'yi çalıştır", 'Xy7kL9amN2pQ4zR8'),
    ('`set -x API_KEY Xy7kL9amN2pQ4zR8`.', 'Xy7kL9amN2pQ4zR8'),
)

# Values cut in two where a grid puts backticks, commas or semicolons, and what follows the value.
SPLIT_VALUES = (('Xy7#kL9a', 'mN2$pQ4!'), ('Xy7#k', 'L9amN2$pQ4!'),
                ('Xy7#kL9amN2', '$pQ4!z'), ('Xy7#\u200bkL9a', 'mN2$pQ4!'))
AFTERS = ('', ' ve devam', '.', ', sonra', "'yi kullan", 'değerini',
          '\nsonraki satır', '\r\nsonraki satır', ' `kod` sonra', '\nsonra',
          '\r\nsonra', '” dedi', "'lerindekilerden geç", '…')


def grid(step, *choices):
    # These three grids retain every three-way combination of the input dimensions.
    return itertools.islice(itertools.product(*choices), 0, None, step)


class SecretEnvAssignmentsTest(SecretCase):
    def accepted(self, text):
        """True when Jev's send gate lets the text through."""
        try:
            advisor._safe(self.store, {'statement': text})
        except ValueError as error:
            self.assertEqual(str(error), 'advisor_sensitive_input')
            return False
        return True

    def kept_or_whole(self, text, value):
        """'kept', 'masked', or None when a part of the value is left or Jev decides otherwise."""
        result, count = redact(text, self.state)
        if result == text:
            return 'kept' if count == 0 and self.accepted(text) else None
        pieces = {plain[i:i + 6] for plain in (value, value.replace('\u200b', ''))
                  for i in range(len(plain) - 5)}
        whole = count >= 1 and '[REDACTED]' in result and not any(piece in result for piece in pieces)
        return 'masked' if whole and not self.accepted(text) else None

    def test_assignments_of_secret_names_keep_the_text_around_them(self):
        for name in SECRET_NAMES:
            for before, assignment, after in (
                    ('', f'{name}={VALUE}', ''), ('export ', f'{name}="{VALUE}"', ''),
                    ('export ', f"{name}='{VALUE}'", ''), ('before\n', f'{name} = {VALUE}', '\nafter'),
                    ('  ', f'{name}: {VALUE}', ''), ('{', f'"{name}": "{VALUE}"', '}'),
                    ('before ', f"'{name}': '{VALUE}'", ' after')):
                with self.subTest(name=name, assignment=assignment):
                    text = before + assignment + after
                    self.assertEqual(redact(text, self.state), (before + '[REDACTED]' + after, 1))

    def test_a_value_is_masked_whole_and_the_text_around_it_stays(self):
        for text, expected in MASKED:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, expected.count('[REDACTED]')))
                self.assertFalse(self.accepted(text))

    def test_names_prose_and_code_stay_text(self):
        for text in (*KEPT, *(f'{name}={VALUE}' for name in OTHER_NAMES)):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertTrue(self.accepted(text))

    def test_backtick_spans_are_masked_whole_or_left_as_written(self):
        # An opening run of 1-6 backticks, a value holding 0-3 in a row, a closing run of 0-6.
        outcomes = set()
        for prefix, opening, inner, (head, tail), closing, after in grid(
                11, ('API_KEY=', 'password: ', '- `OPENAI_API_KEY='), range(1, 7), range(4),
                (*SPLIT_VALUES, ('kisa', '')), range(7), AFTERS):
            value = head + '`' * inner + tail
            text = prefix + '`' * opening + value + '`' * closing + after
            outcome = self.kept_or_whole(text, value)
            self.assertIsNotNone(outcome, text)
            outcomes.add(outcome)
        self.assertEqual(outcomes, {'masked', 'kept'})

    def test_unquoted_spans_are_masked_whole_or_left_as_written(self):
        # A comma or a semicolon ends an unquoted value: there the result is the head of the value
        # redacted on its own, followed by the rest of the text as written.
        wrappers = (('', ''), ('', '`'), ('', '``'), ('', '```'), ('`', '`'), ('`', ''),
                    ('"', '"'), ("'", "'"))
        inners = [''.join(run) for size in range(4) for run in itertools.product('`,;', repeat=size)]
        outcomes = set()
        for prefix, (opening, closing), inner, (head, tail), after in grid(
                11, ('DB_PASSWORD=', 'export DB_PASSWORD=', 'API_KEY: ', 'setx API_KEY ',
                     '- `OPENAI_API_KEY='), wrappers, inners, SPLIT_VALUES, AFTERS):
            value = head + inner + tail
            text = prefix + opening + value + closing + after
            cut = min((value.index(mark) for mark in ',;' if mark in value), default=None)
            if not opening and cut is not None:
                start = prefix + value[:cut]
                shown, count = redact(start, self.state)
                whole = (redact(text, self.state) == (shown + text[len(start):], count)
                         and self.accepted(text) == (count == 0))
                outcome = 'split' if whole else None
            else:
                outcome = self.kept_or_whole(text, value)
            self.assertIsNotNone(outcome, text)
            outcomes.add(outcome)
        self.assertEqual(outcomes, {'masked', 'kept', 'split'})

    def test_setx_values_that_3_17_0_masked_stay_masked(self):
        for text, value in SETX_3_17_0:
            with self.subTest(text=text):
                self.assertEqual(len(SETX_3_17_0_VALUE.findall(text)), 1)
                result, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                for piece in re.findall(r'[A-Za-z0-9]{6,}', value):
                    self.assertNotIn(piece, result)
                self.assertFalse(self.accepted(text))
        # Opening and closing runs of 0-6 backticks and 0-3 in a row in the value.
        values = (('Xy7kL9am', 'N2pQ4zR8'), ('$Xy7k', 'L9amN2pQ'), ('kisa', 'mN2pQ4zR8'),
                  ('Xy7kL9a', ''), ('"Xy7kL9am', '"'), ('Xy7#kL9', 'a,mN2$pQ4!'), ('Ab1cde', ''))
        afters = ('', ' /M', ' && echo ok', ', sonra', "'yi kullan", '"', '\nsonra', '” dedi')
        masked = 0
        for prefix, opening, inner, (head, tail), closing, after in grid(
                5, ('setx API_KEY ', 'setx /m DB_PASSWORD ', 'set -x API_KEY ', '`setx API_KEY '),
                range(7), range(4), values, range(7), afters):
            value = head + '`' * inner + tail
            text = prefix + '`' * opening + value + '`' * closing + after
            if not SETX_3_17_0_VALUE.search(text):
                continue
            masked += 1
            result, count = redact(text, self.state)
            self.assertGreaterEqual(count, 1, text)
            for piece in re.findall(r'[A-Za-z0-9]{6,}', value):
                self.assertNotIn(piece, result, text)
        self.assertGreater(masked, 4000)

    def test_variable_name_with_an_empty_assignment_after_a_label_stays_text(self):
        def card(text):
            # A card's statement is a JSON string inside JSON: other marks follow the closing backtick.
            statement = json.dumps(dict(text=text, excerpt_truncated=False, project='p'), ensure_ascii=False)
            return ['kurulum nasil', [dict(id='n1', title='Kurulum', statement=statement,
                                           scope='project:p', domains=['note'])]]

        labels = ('Token: ', 'API key: ', 'password: ', '- Secret: ', 'OPENAI_API_KEY=')
        names = (('OPENAI_API_KEY', '`'), ('GITHUB_TOKEN', '`'), ('DB_PASSWORD', '``'))
        afters = ('', ' gerekli', '.', ', sonra', "'yi ayarla", ' ve `ANTHROPIC_API_KEY=` gerekli',
                  '\nsonra', '.\nsonra', '...', '!?', ',\n- sonraki', "'yi\nayarla", '’nin.', '”\nsonra', '"')
        for label, (name, wrap), after in itertools.product(labels, names, afters):
            for form in (name, name + '='):
                text = label + wrap + form + wrap + after
                with self.subTest(text=text):
                    self.assertEqual(redact(text, self.state), (text, 0))
                    self.assertTrue(self.accepted(text))
                    advisor._safe(self.store, card(text))
            for value in (wrap + name + '=' + SECRET + wrap, wrap + SECRET + wrap, wrap + name + '=`' + SECRET + wrap,
                          wrap + name + '=' + wrap + SECRET, wrap + name + '=' + wrap + '.' + SECRET,
                          wrap + name + '=' + wrap + '"' + SECRET):
                text = label + value + after
                with self.subTest(text=text):
                    result, count = redact(text, self.state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn('Xy7kL9', result)
                    self.assertNotIn('N2pQ4zR8', result)
                    self.assertFalse(self.accepted(text))
                    with self.assertRaises(ValueError):
                        advisor._safe(self.store, card(text))
        # The JSON form of a card or a line break puts escapes behind an empty quoted value, which then
        # read as a value: only the plain form is accepted.
        for label, (name, wrap), empty, after in itertools.product(labels, names, ('=""', "=''"), afters[:6]):
            text = label + wrap + name + empty + wrap + after
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertTrue(self.accepted(text))

    def test_pem_body_is_masked_without_trailer_and_does_not_swallow_prose(self):
        begin = "-----BEGIN PRIVATE KEY-----"
        body = "QUJD" * 16  # Synthetic base64, no private key.
        escaped = json.dumps(f'{begin}\n{body}\n-----END PRIVATE KEY-----')
        self.assertEqual(redact(escaped, self.state), ('"[REDACTED]"', 1))
        text = f"{begin}\r\n{body}\r\n{begin}\r\n{body}\r\nLabel: retained words"
        self.assertEqual(redact(text, self.state),
                         ("[REDACTED]\r\n[REDACTED]\r\nLabel: retained words", 2))

    def test_turkish_letters_in_a_prefix_never_hide_the_value(self):
        # Unicode IGNORECASE lets [a-z] match İ and ı.
        for name in ('KİŞİSEL_API_KEY', 'GİZLİ_TOKEN', 'ŞİFRE_PASSWORD', 'MÜŞTERİ_SECRET',
                     'MÜŞTERI_API_KEY', 'çalışma_alanı_token', 'ÖZEL_PASSWD'):
            for text in (f'{name}={VALUE}', f'export {name}="{VALUE}"', f'"{name}": "{VALUE}"'):
                with self.subTest(text=text):
                    filtered, count = redact(text, self.state)
                    self.assertEqual(count, 1)
                    self.assertNotIn(VALUE, filtered)
                    self.assertTrue(filtered.endswith('[REDACTED]'), filtered)
                    kept = filtered[:-len('[REDACTED]')]
                    self.assertTrue(text.startswith(kept), filtered)

    def test_jev_safe_rejects_prefixed_keys_and_values_after_json_escaping(self):
        for name in NAMES:
            assignment = f'export {name}="{VALUE}"'
            for value in (assignment, {'excerpt': assignment}, {name: VALUE},
                          {'statement': json.dumps({'text': assignment})}):
                with self.subTest(name=name, value=value):
                    with self.assertRaisesRegex(ValueError, '^advisor_sensitive_input$'):
                        advisor._safe(self.store, value)

    def test_installed_note_create_keeps_secrets_out_of_note_and_index(self):
        env = isolated_env(self.root / 'home')
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        cli = self.vault / 'beyin.py'
        enabled = run_here(cli, ['preferences', '--secret-filter', 'on'], self.vault, env)
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        code = 'tokenizer.pad_token = tokenizer.eos_token'
        lines = [f'export {name}="{VALUE}"' for name in NAMES]
        lines += [f'setx TYPESAFE_API_KEY "{VALUE}"', f'os.environ["OPENAI_API_KEY"] = "{VALUE}"',
                  f'KİŞİSEL_API_KEY={VALUE}', f'AWS_SECRET_ACCESS_KEY={VALUE}']
        created = run_python(cli, ['note-create', '--json'], self.vault, env,
                             {'source': 'notes/env-assignments.md', 'text': '\n'.join([*lines, code])})
        self.assertEqual(created.returncode, 0, created.stderr)
        result = json.loads(created.stdout)
        self.assertEqual(result['redacted'], len(lines))
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertEqual(stored.count('[REDACTED]'), len(lines))
        self.assertNotIn(VALUE, stored)
        self.assertIn('os.environ[[REDACTED]', stored)
        self.assertIn('KİŞİ[REDACTED]', stored)
        self.assertIn(code, stored)
        synced = run_python(cli, ['sync'], self.vault, env)
        self.assertEqual(synced.returncode, 0, synced.stderr)
        for database in self.state.rglob('*.sqlite3*'):
            self.assertNotIn(VALUE.encode(), database.read_bytes(), database.name)

    def test_auto_context_blocks_prefixed_assignments_before_transport(self):
        # The public control must actually reach the injected transport. No real
        # HTTP call is possible, even while reproducing the pre-fix leak.
        unhurried_advisor(self, advisor)
        for name in (*NAMES, 'PUBLIC_API_KEY_NAME'):
            for location in ('prompt', 'note'):
                with self.subTest(name=name, location=location), ScratchDirectory(
                        dir=self.root) as directory, patch.dict(
                            os.environ, {'TYPESAFE_API_KEY': 'synthetic-key'}, clear=True):
                    root = Path(directory)
                    vault = root / 'vault'
                    vault.mkdir()
                    store = runtime.MemoryStore(root / 'state', vault)
                    assignment = f'export {name}="{VALUE}"'
                    text = 'Quartz deploy site instructions.'
                    query = QUERY
                    if location == 'note':
                        text += '\n' + assignment
                    else:
                        query += '\n' + assignment
                    (vault / 'deploy.md').write_text(text, encoding='utf-8')
                    store.ingest(dict(id='deploy', title='deploy', text=text, source='deploy.md'))
                    client.set_mode(store.state_dir, 'on', enable=['auto_context'])
                    calls = []

                    def transport(url, body, key, timeout):
                        calls.append(body)
                        answers = {'topical': {'type': 'noul', 'noul': 0.9}}
                        answers.update({ident: {'type': 'noul', 'noul': 0.9}
                                        for ident in body['state']['notes']})
                        return {'answers': answers}

                    local = store.context_for('claude', query, strict=True, budget_chars=6000)
                    self.assertEqual([record['id'] for record in local['records']], ['deploy'])
                    result = advisor.auto_context(store, 'claude', query, local, budget_chars=6000,
                                                  transport=transport)
                    if name == 'PUBLIC_API_KEY_NAME':
                        self.assertEqual(len(calls), 1)
                        self.assertIn(VALUE, json.dumps(calls))
                    else:
                        self.assertFalse(calls, 'Sensitive assignment reached the offline transport')
                        self.assertEqual(result, local)
                        log = (store.state_dir / 'jev-calls.jsonl').read_text(encoding='utf-8')
                        rows = [json.loads(line) for line in log.splitlines()]
                        self.assertEqual([row['outcome'] for row in rows], ['skipped_sensitive'])
                        self.assertNotIn(VALUE, log)


if __name__ == '__main__':
    unittest.main()
