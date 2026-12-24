# emu-lease

並行して動くエージェントのセッションに、AAOS エミュレータを1台ずつ割り当てる仕組み。

## 仕様

- 仕様の正は [docs/spec.md](docs/spec.md)。実装・レビューの判断はこのファイルに従う
- 設計は [docs/design.md](docs/design.md)。設計を変える時は docs/design.md も同じ PR で直す
- 元の issue は usa0w0/workbench#19。引き継ぎ時点の記録として残す
  - 読み方: `gh issue view 19 -R usa0w0/workbench --comments`
- 進捗はこのリポジトリの issue で管理する。workbench の issue には進捗を書かない

## 仕様を変える時

`docs/spec.md` を PR で変更する。完了条件を変える場合は、PR に変更前後と理由を書き、マージ後に同じ内容を元の issue（usa0w0/workbench#19）にコメントする。

## ブランチ運用

- `main` と feature ブランチだけの GitHub flow
- `main` から `feature/<内容を表す短い英語>` を切り、PR を `main` に向ける。`main` に直接コミット・push しない
- 1つの issue につき1つの PR。マージはユーザーが GitHub 上で行う
- マージ後、feature ブランチは削除する

## 開発

- Python 3.9 と標準ライブラリだけで書く。macOS の `/usr/bin/python3` で動かす
- PR を出す前に `/usr/bin/python3 -m unittest discover` を通す（CI も同じテストを実行する）
- 手元で試す時は `EMU_LEASE_HOME` に別のディレクトリを指定し、普段の状態（`~/.emu-lease`）を触らない

## リリース時

`docs/spec.md` の完了条件を1つずつ実際に確かめる。元の issue 本文の完了条件を `docs/spec.md` の内容に合わせたうえで、満たしているものにチェックを付け、確認方法をコメントする。満たしていないものがあれば、チェックを付けずにその旨をコメントする。close と shipped はユーザーが行う。
