# emu-lease

並行して動く Claude Code と GitHub Copilot のセッションに、AAOS エミュレータを1台ずつ割り当てる。

- 動作確認を頼まれたセッションが1台借り、終わったら返す。空きがなければ、空くまで待つ
- エミュレータは1つの AVD から必要な時に起動し、返却時に止める。セッションの台は画面を出さない
- 返し忘れた台は、他のセッションが必要とした時に自動で返却される

仕組みは [docs/design.md](docs/design.md) を参照。

## 準備

必要なもの: macOS、Android SDK（`emulator` と `platform-tools`）、AVD 1つ。`view` を使うなら `scrcpy`（`brew install scrcpy`）。

```sh
git clone https://github.com/usa0w0/emu-lease.git
cd emu-lease
./install.sh
emu-lease status
```

`install.sh` は、コマンドを `~/.local/bin` に、スキルを `~/.claude/skills` と `~/.copilot/skills` にリンクする。更新は `git pull` だけでよい。動いているセッションでは、スキルは次に立てた時から使われる。

### 指示ファイルに書く1行

スキルを読まずに直接 `adb` を実行されると防げない。`~/.claude/CLAUDE.md` と `~/.copilot/copilot-instructions.md` に次の1行を足しておく。

```
Android エミュレータを使う時は、adb や Gradle を直接実行せず、必ず emu-lease のスキルに従う。
```

### 承認を減らす

Claude Code で毎回の承認を省くには、`~/.claude/settings.json` の `permissions.allow` に次を足す。`emu-lease run` は任意のコマンドを実行できるので、`run` は許可したいものだけに絞る。

```json
["Bash(emu-lease acquire *)", "Bash(emu-lease acquire)", "Bash(emu-lease release)", "Bash(emu-lease status)", "Bash(emu-lease run -- adb *)"]
```

## 使い方

| したいこと | コマンド |
| --- | --- |
| 空き状況を見る | `emu-lease status` |
| 自分で操作する台を確保する | `emu-lease acquire --user` |
| 番号の台を返却する | `emu-lease release 1` |
| セッションの動作確認を覗く | `emu-lease view 1` |

`view` は見るだけの窓で、クリックやキー入力は台に届かない。閉じても動作確認は続く。

### 自分の台にインストールする

複数の台が動いている時に `./gradlew installDebug` をそのまま実行すると、セッションの台にも入る。`emu-lease run --user --` を付けると、自分の台だけに届く。後ろには、どのタスクやコマンドでも書ける。

```sh
emu-lease run --user -- ./gradlew installStagingDebug
emu-lease run --user -- adb logcat
```

Android Studio から実行する時は、画面で自分の台を選ぶ。

台の確保と返却は、セッションに「手で触る台を確保して」のように頼んでもよい。

### 画角などを変える

1. `emu-lease status` で、全台が空きになっていることを確かめる
2. AVD を Android Studio などから普通に起動し、調整して閉じる

以後に貸し出す全台に反映される。普通に起動している間は貸し出せない。

## 設定

`~/.emu-lease/config.json` に、変えたいものだけを書く。

| 項目 | 既定 | 意味 |
| --- | --- | --- |
| `avd` | 自動 | 貸し出しに使う AVD の名前。AVD が2つ以上ある時は必須 |
| `slots` | `2` | 同時に貸し出す台数 |
| `sdk` | 自動 | Android SDK の場所。省略すると `ANDROID_HOME` と標準の場所から探す |
| `boot_timeout` | `180` | 起動を待つ秒数 |
| `session_idle_minutes` | `30` | セッションの台を、返し忘れとみなすまでの分数 |
| `user_idle_minutes` | `60` | ユーザーの台を、返し忘れとみなすまでの分数 |
| `user_audio` | `false` | ユーザーの台で音を出す。マイクの使用を許可していない PC では、エミュレータが落ちることがある |

例:

```json
{ "avd": "aaos14", "slots": 3 }
```

エミュレータのログは `~/.emu-lease/emulator-<番号>.log` に残る。

## 外す

```sh
rm ~/.local/bin/emu-lease ~/.claude/skills/emu-lease ~/.copilot/skills/emu-lease
```
