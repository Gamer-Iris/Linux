<!--
######################################################################################################################################################
# ファイル   : operations.md
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
-->

[← README](../README.md) ／ [公開停止](#公開を止める) ／ [ubuntu-101停止](#ubuntu-101の停止と移設) ／ [隔離](#侵害が疑われるとき) ／ [鍵の紛失](#pcの接続鍵を失ったとき)

## 運用の入口

1. ubuntu-101の管理ユーザーで `cd ~/Linux/platforms/setup` を実行します。
2. 特記がなければ `./setup.sh` を使い、別の入口から並行操作しません。<br>
    失敗時は保守の印を残し、同じ指定で再開します。
3. 削除前に対象を確認し、承認します。<br>
    管理下Podの一時領域、超過世代、[月次の検査環境](#外部バックアップと復元の確認)のうち承認済みの削除は除きます。

### 公開を止める

公開中・公開中断後・停止失敗後に、ubuntu-101の管理ユーザーで行います。<br>
侵害の疑いがある場合や操作できない場合は[物理機で隔離](#侵害が疑われるとき)します。

1. `cd ~/Linux/platforms/setup` で移動し、`./setup.sh unpublish` を実行します。<br>
    通常は[ルーターの転送3件](minecraft.md#ルーターでの公開準備)を残します。
2. ゲームの遮断、Tunnelの台数・Pod・接続ゼロ、mainへの停止記録を確認します。
3. 遮断を確認できなければ、通信の復旧を待たず[緊急停止](#侵害が疑われるとき)します。
4. 停止未完了や新たな停止要求があれば手作業の差分を残し、再公開しません。<br>
    通信復旧後に同じコマンドを実行します。<br>
    `recover-game`だけでは停止の印は消えません。

| 停止時の状況 | 確認すること |
|---|---|
| 先行指示の失敗 | ゲームの遮断と並行してクラスタを再照合し、Tunnelの停止を再試行します。<br>先行は最長10秒、最初の再指示は20秒、以後は残り時間が上限です。 |
| 確認の期限 | 手動停止・再試行は指示成功時に最長600秒、時限の初回・外部確認・緊急遮断は90秒です。 |
| 排他の競合 | 先に両方の遮断を指示し、未適用の変更は配備しません。<br>後から入った停止の印は残るため、未完了なら`unpublish`を再実行します。 |
| 保守からの復帰 | 保守後の停止理由を表示できなくても再遮断・通知とほかの復帰を続けます。 |
| 通知の失敗 | 緊急通知の未達は6時間ごとのhealthで再送します。 |

<a id="proc-6"></a>
## 外部バックアップと復元の確認

初回・作り直し・鍵移行後は[保存先と復号鍵](#保存先と復号鍵)を先に確認します。

1. [提案用の認証](#版の提案用の認証)を用意し `./setup.sh operations` を実行します。
2. 月次の検査VM・検査namespace・PVCの自動削除に同意する場合だけ次を入力します。<br>
    `ENABLE MONTHLY RESTORE CLEANUP`
3. 認証登録・全退避・隔離復元後に完了記録とtimerを確認します。

- DB・PVC退避中は共用DBとMinecraft、有効時のNavidrome、監視の組ごとに停止します。
- 退避失敗時は未完了世代を残し、アプリと自動同期を戻します。
- 強制終了後は次の運用処理か `linux-backup-recover.service` で復帰を確認します。
- 復帰失敗時は記録を残して再試行し、復元・認証・設定・資源の変更失敗時は停止を維持します。

| 保存するもの | 方法 | 復元検査 |
|---|---|---|
| VM ubuntu-101・ubuntu-201・ubuntu-301 | pve-01〜pve-03のvzdumpを暗号化して外部保存 | 検査VM 901・902・903へ復元し、NICなしで起動してguest agentとOSを確認 |
| DB 3件とユーザー権限 | MariaDBの論理dump、ユーザー・権限、テーブル構造と行数 | 隔離した同じimageのMariaDBへ投入し構造・行数・権限を照合 |
| アプリのPVC | 書き込みを止め、所有者・権限・拡張属性付きtarを暗号化 | 別PVCへ展開し、ファイル内容・所有者・権限を照合 |
| 音楽のSMB PVC | バックアップ対象外 | 音楽利用時は読み取り専用mountとPVCの対応を確認 |
| etcd | TLS接続のsnapshotと実行image digest | 通信を遮断したetcdへhash検証付きで復元し、revisionとKubernetesのキーを照合 |
| Sealed Secrets復号鍵 | 全世代の鍵Secretを暗号化 | recovery-unsealで既存SealedSecretを復号し、実際のSecretと一致を確認 |
| 9台の構成、SSH鍵、設定、制御用記録 | 外部へ暗号化して保存 | 転送前後のchecksumと暗号化・復号の成功を照合 |

### 保存先と復号鍵

TrueNAS-401の既存のバックアップ用SMB共有を使います。<br>
音楽用の `smb.*` と同じ共有は指定できません。

1. 共有管理者に `backup.smb_server` と `backup.smb_share` を確認します。
2. `backup.smb_username` と `backup.smb_password` を確認します。
3. 全世代分と `backup.minimum_free_gib` の空き、Cephに検査VM・PVC・DB分と余裕が必要です。
4. `backup.key_passphrase` は20文字以上にし、退避本体と別に保管します。
5. 初回の鍵生成・復号確認後、recovery一式を作業PCの保護された別媒体にも保存します。

| 鍵 | 保存場所 |
|---|---|
| 復号用鍵 | `~/.local/state/linux-setup/backup-keys/` |
| recovery-key.gpgと公開鍵 | `linux-production/クラスタUID/recovery/` |

| 対象 | 確認すること |
|---|---|
| 書込先 | 書込先は `linux-production/クラスタUID/` で、別UIDの削除は[専用手順](#旧クラスタのバックアップを整理する)に限ります。 |
| 接続中 | SMB認証は権限600の一時ファイルで渡し、SMB 3.1.1の暗号化接続中はpve-04を再起動しません。 |
| 復号鍵 | 鍵か合言葉を失うと復元できません。<br>pve-04とTrueNASの同時喪失に備え別媒体にも保管します。 |
| 復元元 | 復元は認証済みの世代に限ります。 |

### 定期処理

ubuntu-101のsystemd timerを使い、停止中に過ぎた分は起動後に実行します。

| 定期処理 | 日本時間 | timer | setup.shの引数 | OnCalendar | 実行元 | 内容 |
|---|---|---|---|---|---|---|
| 日次バックアップ | 月〜土 04:00 | `linux-backup-daily.timer` | `backup --scheduled` | `Mon..Sat *-*-* 04:00:00 Asia/Tokyo` | ubuntu-101 | DB、PVC、etcd、構成、鍵 |
| Minecraftバックアップ | 毎日 02:00、08:00、14:00、20:00 | `linux-backup-minecraft.timer` | `backup-minecraft --scheduled` | `*-*-* 02,08,14,20:00:00 Asia/Tokyo` | ubuntu-101 | ワールドを退避 |
| 週次バックアップ | 日曜 04:00 | `linux-backup-weekly.timer` | `backup --full --scheduled` | `Sun *-*-* 04:00:00 Asia/Tokyo` | ubuntu-101 | 日次対象とVM 3台 |
| 復元確認 | 毎月1日 05:00 | `linux-restore-monthly.timer` | `restore-monthly --scheduled` | `*-*-01 05:00:00 Asia/Tokyo` | ubuntu-101 | 隔離した環境で復元を確認 |
| OS更新 | 火曜 01:00 | `linux-operations-update.timer` | `update --scheduled` | `Tue *-*-* 01:00:00 Asia/Tokyo` | ubuntu-101 | 9台を順番に更新し、確認が必要な対象は保留 |
| 本番確認 | 木曜 08:35、10:10、12:20 | `linux-confirmation.timer` | `confirmation-weekly --scheduled` | `Thu *-*-* 08:35:00、10:10:00、12:20:00 Asia/Tokyo` | ubuntu-101 | 成功後は同じ週の再試行を見送る |
| 状態確認 | 毎日 00:00、06:00、12:00、18:00 | `linux-operations-health.timer` | `health --scheduled` | `*-*-* 00,06,12,18:00:00 Asia/Tokyo` | ubuntu-101 | Helm、Argo CD、node、容量、kubelet、Ceph、Minecraft |

| 重複・遅延 | 次に確認すること |
|---|---|
| 定期は最長6時間、手動は30秒待機 | 時間切れなら実行中の処理、同日更新の全退避で日次を省けば `backup-skipped.json` |
| 5分ごとのBedrock公開IP確認 | 4分で打ち切った理由、次回の結果。<br>自動取得の最初と直近の失敗が1時間以上離れるとhealthで警告。<br>保守による見送りは数えず、同じIPでも取得成功で解消 |
| health・SSH監査 | 相手の完了から7時間超で24時間ごと、復帰時に1回通知 |
| 定期health | Discord有効時は6時間排他を取れない場合も通知 |

#### 定期処理の確認

- [OS更新](#osを更新する)の予約は `./setup.sh update --scheduled` で、`--yes update` は不可です。
- Minecraftの定期退避はserver1・2を止めず、切断後は保存再開を確認し転送未完了は失敗とします。
- `minecraft-six-hour` の目録と一致する7日超の世代だけを自動削除します。
- healthはArgo CD管理者認証を確認し、14日超の日付付き圧縮ログを整理します。
- OS更新後にautoremoveは使わず、復元は暗号化退避、Deployment消失時はArgo CDを使います。
- 自動同期を停止前の設定へ戻し、既存のlockを消しません。
- 確認試験でSTART・END・FAILEDと非0終了、CSIの割当・書込・隔離復元を確認します。

### 手動の全退避と整理

1. `./setup.sh backup --full` の識別子だけを記録し、秘密の値を残しません。
2. 検査VM 901〜903に別世代があれば先に整理し、ほかのVMは上書きしません。<br>
    順に起動・停止し、空き5 GiB未満では起動しません（1 CPU・2 GiB、NIC・自動起動なし）。

| 操作 | 入口 | 確認・承認 |
|---|---|---|
| 最新の全退避を検査 | `./setup.sh restore-verify` | 別世代は `./setup.sh restore-verify --run 識別子` |
| 検査namespace・PVC・PV・VMを削除 | `./setup.sh cleanup-restore --run 検査した識別子` | `DELETE 識別子` |
| 超過世代や失敗分を整理 | `./setup.sh prune-backups` | 下の表で対象ごとに承認 |
| 現設定の外部復元確認後、Minecraft初期設定前のローカル退避を削除 | `./setup.sh cleanup-initial` | `DELETE INITIAL BACKUPS` |

初期退避を消すと稼働データの退避は残りますが、初期設定前には戻せません。

| 退避の管理 | 確認すること |
|---|---|
| 保管数 | 保管数は `backup.keep_daily` と `backup.keep_weekly` です。 |
| 自動整理 | `backup.auto_prune=true` の同意時だけ退避完了後に自動削除します（既定false）。 |
| 保持対象 | 別クラスタ・復元確認済み・処理中・切戻し期限内の世代 |
| 空き不足 | 下限の2倍未満で通知。<br>下限未満は整理で空きを確保してから新規退避・復元を実行 |

1. 既存の保存先と鍵を確認できれば、空き不足でも`./setup.sh prune-backups`を実行できます。
2. 表示された対象を確認し、消す場合だけ次の語を入力します。
3. 中断時は同じコマンドで残りを確認します。

| 削除する対象 | 承認の語 |
|---|---|
| 失敗から復帰済みの転送残り（世代・名前・合計容量を確認） | `DELETE INCOMPLETE` |
| 保管数を超えた完了世代と同世代のローカルetcd snapshot | `DELETE BACKUPS` |
| 保管数を超えた同期前の資材（機器名と対象を確認） | `DELETE SYNC COPIES` |
| 保管数を超え、期限も過ぎた更新用の控え | `DELETE UPGRADE COPIES` |

- 自動整理は転送残り・同期前の資材・更新用の控えを残し、所有不明・未登録の物は手動でも消しません。
- 資材と控えは`backup.keep_weekly`件と切戻し期限内の分を残し、新しい全退避の復元確認後に整理します。
- 同期前の資材にstashや同期先にない履歴がある場合、または履歴の照合記録がない場合は残します。

## 本番アプリのデータを戻す

現クラスタで目録を認証できた完了世代だけを使います。<br>
通常日次とゲーム単独の隔離検査では、全退避の検査記録を更新しません。

| 選ぶ世代 | 戻す内容 |
|---|---|
| 全退避・通常日次 | 同じ世代のDBと対象PVC。<br>VM、etcd、音楽共有は変更しない |
| `minecraft-six-hour` | server1とserver2のデータだけ。<br>現用DBとproxyを維持し、ログ・キャッシュ・BlueMapの生成地図は対象外 |

1. ubuntu-101で世代の識別子と時刻を確認し、停止時間と各PVCの展開領域を確保します。<br>
    ubuntu-101には暗号文1件分と1GiBの空きが必要です。<br>
    全退避・通常日次では変更可能なパスワード以外の設定を退避時とそろえます。
2. `./setup.sh restore-verify --run 識別子` で隔離先に展開します。<br>
    ゲーム単独では両サーバーの検算に合格したことを確認します。
3. ゲーム単独では両ワールドの時点と現用DBの構造・権限・行数・検体の差を確認します。<br>
    整合が不明なら承認せず、同じ世代のDBを含む退避を選び直します。
4. `./setup.sh restore-apps --run 識別子` に同じ世代を指定します。<br>
    隔離復元結果と対象PVCを照合します。
5. 現用データの全退避と切替に同意する場合だけ `RESTORE APPLICATION DATA` と入力します。<br>
    ゲーム単独で承認後にDBが変わったら、停止中に再照合します。<br>
    整合する場合だけ同じ語で再承認します。
6. 全件切替後は元データが消えます。<br>
    現認証で退避共有への接続とDB・Minecraft・管理者の動作を確認します。<br>
    全退避・通常日次から戻し、音楽を使う場合はNavidromeの認証も確認します。<br>
    Cloudflareが意図した公開状態か確認します。
7. `./setup.sh cleanup-restore --run 識別子` で検査先を確認します。<br>
    `DELETE 識別子` で回収します。

### 作業Podの照合と復元の再開

復元と権限変更の再開時は、処理番号とPod・PVCのUIDが一致する作業Podだけを回収します。

1. 処理番号やUIDが違う場合は、所有を確認するまで止めます。
2. 復元の再開時はubuntu-101で原因を直し、世代と設定を変えずに同じ指定で再開します。<br>
    ゲームの隔離検査では展開済みのデータを再検算します。
3. 検算できない展開途中のデータは上書きせず、`cleanup-restore`で隔離先を確認して回収します。<br>
    同じ世代で`restore-verify`をやり直します。

### ubuntu-101を移設した間の退避

| 移設時 | 確認すること |
|---|---|
| 保存先 | pve-02・pve-03への移設中は毎日04時に現UIDの `degraded-世代ID` へ退避します。 |
| 対象 | 対象はDB・PVC・etcd・暗号設定・ubuntu-101の構成と設定・状態・Sealed鍵です。 |
| 復元の確認 | 完了と隔離復元済みは別で、隔離復元は確認試験と新環境への取込前に行います。 |

- 日次整理・旧UID一括削除から除き、pve-01復帰後の通常full成功時に自動整理の設定に従います。
- keep_daily分を別枠で残し、最新1件と保守中の世代を保護します。
- 失敗時はアプリを再開し次の予約で再試行、連続2回で緊急通知、未達は `degraded-notice-*` に残します。
- 配置不明でもクラスタ確認ができればMinecraftの6時間退避を続けます。

### ubuntu-101のOSが破損したとき

ubuntu-101のOSだけが破損し、現用CephFSのDBとアプリを残せるときに使います。<br>
侵害の疑いがあれば[隔離と保全](#侵害が疑われるとき)を優先します。

1. この版の通常fullを確保し、復旧ツールの未配布・期限超過の警告がないことを確認します。<br>
    healthの期限は日次36時間・full 8日で、配布失敗時は次の退避で再配布します。
2. 緊急停止・保守・移設中や3機の印を確認できない場合は中止します。
3. ubuntu-101の停止とswap・ダンプの無効を確認し、ubuntu-101を所有する物理機のrootで実行します。

```bash
python3 -I /var/lib/linux-setup/recovery/reader.py
```

4. ubuntu-101の停止理由・電源・対象を確認し、`STOP WRITES` で公開遮断と書込み停止を承認します。<br>
    対象poolの全PGがactiveで、別機の複製2つ以上と空き・読書きが必要です。<br>
    Ceph警告が出るたびに内容を確認し、続ける場合だけ `CEPH` と入力します。
5. ubuntu-201・ubuntu-301のゲーム保存・DB終了と停止を待ち、失敗時はVM・段階・原因を見て選びます。

| 状況 | 選択 |
|---|---|
| 原因を直して同じ段階から再開 | `RETRY` |
| 残りの準備を省き、NICを残してOSを正常停止 | `SHUTDOWN` |
| 正常停止の受付後に時間切れ | 未書込みデータの喪失を承認する場合だけ対象VM番号を入力 |

6. 停止・NIC切離しとCephFS保全後、SMBユーザー名、パスワード、復旧パスフレーズを非表示で入力します。<br>
    TrueNASの設定は変えず、暗号化した読取専用接続を使います。
7. SMBが使えない場合だけユーザー名を空欄にし、次の媒体と合言葉を使います。
    - ext4のラベルは `LINUX-RECOVERY`
    - `linux-production/旧UID/` に暗号文とrecoveryを保存
    - `/mnt/linux-recovery` に接続済みなら `ro,nodev,nosuid,noexec` が必要
8. VMはfull、制御面は最新の完了日次か以後のfullを使い、`STAGE 901` でNICなしの901へ展開します。
9. PV外の一覧が出たら、保全して進む場合だけ `KEEP EXTRA` と入力します。
10. 表示世代以降の制御面の変更は失われるため、認証変更の途中なら中止します。
11. 完了日時も確認し、退避後に認証変更がないと断定できる場合だけ `SWITCH 101` で切り替えます。
12. 旧ディスクを残します。<br>
    ubuntu-101のAPIとnode、ubuntu-201・ubuntu-301の順で復帰を確認します。<br>
    公開は停止したままです。
13. 3台のonbootとcloud-initの復元後、新しい通常fullの完了を待って同じ入口を再実行します。
14. `CLEAN 901` で旧ディスク・空の901・PV対応分のsnapshotの削除を承認します。<br>
    PV外は残し、回収前の解体と月次VM復元確認は行いません。
15. 元が有効だったOS更新・ゲーム復旧のタイマーの有効化、稼働と次回時刻を確認します。

| 中断・失敗 | 次の操作 |
|---|---|
| 復号中のログ交換・欠落・切詰め・読取不能 | 未確認として扱い、原因を調べる |
| 再隔離が未確認 | 物理機で緊急停止し、隔離を維持 |
| 移動中・ubuntu-101の確認中 | 同じ入口で `RESUME`、または `ROLLBACK` で元に戻し停止・隔離を維持して全損復旧へ |
| PV・PVC・実体・Secret・設定の不一致、worker起動段階以後の切戻しが必要 | [全損復旧](#全損したクラスタへアプリを戻す)へ進む |
| 所有不明・展開途中の901 | 上書きせず保全 |
| その他の中断・タイマー未確認 | 同じ入口で再開 |

## 全損したクラスタへアプリを戻す

[公開を停止](#公開を止める)し、新旧のクラスタを同時に稼働させません。<br>
音楽共有の使用設定（`features.smb`）は復旧前とそろえます。

1. TrueNAS-401も失った場合は独立コピーから[保存先](#保存先と復号鍵)を復旧します。<br>
    退避本体、`recovery`の鍵一式、旧合言葉が欠けていれば止めます。
2. `linux-production`の旧UIDと、認証済みの全退避・通常日次・縮退日次から1世代を選びます。<br>
    ゲーム単独と音楽は対象外です。
3. 縮退時は`--run`に`degraded-`を除いた識別子を使います。<br>
    元のubuntu-101の状態記録は不要です。
4. 旧機が健全でまだ稼働中なら、退避を確保してから[解体](setup.md#解体と最初からの作り直し)します。<br>
    ubuntu-101がなければ設定統合・旧機解体・9台での鍵復旧をせず、設定とPC鍵の別保管分を使います。
5. 紛失した旧鍵を失効し、発行元で認証を再発行します。<br>
    pve-06の有効な初回鍵がなければ、管理者がコンソールで接続権を戻すまで止めます。
6. 解体で統合した設定か、控えを基に雛形から作った設定で、旧DB名・ユーザー・アプリ管理者・公開URLをそろえます。<br>
    Minecraftの管理者・入場者もそろえ、追加は復旧後に通常設定変更で行います。
7. 空の機器とディスクを再照合し、既存資源は消さず所有と保全先を確認します。
8. `backup.key_passphrase` に旧合言葉を入れ、復旧した共有を退避先に指定します。
9. [構築手順](setup.md#pve-01でproxmoxを実行する)でproxmox、新しいPC鍵の回収、all、appsまで進めます。<br>
    operationsの前に新しいubuntu-101の管理ユーザーで次を実行します。<br>
    旧UIDは読取専用ですが、同じ資格の別接続から変更しないでください。

```bash
cd ~/Linux/platforms/setup
./setup.sh restore-apps --source-cluster 旧クラスタUID --run 復元元の識別子
```

10. 隔離復元後、DBの構造・行数・権限と本番PVC一覧を確認します。<br>
    世代とゲームの状態もDBと整合する場合だけ `RESTORE APPLICATION DATA` で承認します。
11. 新環境の退避とDBを含むPVCの復元後、現認証での動作を確認します。<br>
    SQL投入は隔離DBだけで、VMとetcdは新環境のものを使います。
12. [検査先を整理](#手動の全退避と整理)し、`./setup.sh operations` と[公開前の最終確認](#公開前の判定と項目の変更)を行います。

作り直しの確認試験は検証データだけの新環境で行い、新旧UIDのDBとファイルの一致を確認します。<br>
空き不足やnamespace・PVC名の不足・重複で止まったら、対応を直して同じ指定で再開します。

## 旧クラスタのバックアップを整理する

旧クラスタからの復元が不要になったときだけ使います。

1. 作り直し後のoperationsを完了し、新クラスタの全退避と復元確認を確保します。
2. 現UIDを避け、共有の旧UIDだけを指定します。<br>
    `./setup.sh cleanup-retired-backups --source-cluster 旧クラスタUID`
3. `linux-production/旧クラスタUID/` の相対パスと容量を確認します。
4. 復号鍵も消えて復元できなくなることに同意した場合だけ `DELETE OLD 旧クラスタUID` を入力します。

所有や作成記録が不明なもの、記録外・リンク・確認後の変更があれば停止します。<br>
中断時は設定と削除記録を変えず同じコマンドで再開し、承認済みの残りだけを消します。

<a id="proc-13"></a>
<a id="argocd-password"></a>
<a id="database-password"></a>
## パスワードを変更する

1. ubuntu-101の `settings_secret.yml` で次のパスワードだけを変更します。
    - 共通・node別のsudo、DB rootと3ユーザー
    - Grafana・Argo CDの管理者、RCON、退避用の共有
    - 音楽利用時はNavidromeの管理者と音楽用の共有
2. 改行なしの16文字以上とし、SMBは共有管理者から新認証を受け取り、旧認証も有効な間に変更します。
3. `./setup.sh rotate-passwords` で全退避後の新認証を確認します。
4. 以前の検査環境を確認付きで削除し、`./setup.sh operations` で新設定の復元を確認します。

- TrueNASは操作せず、`backup.smb_password` は旧認証で退避し新認証で同じ世代を読みます。
- OSも変更する場合は、先に現在のsudo認証を確認します。
- 新旧の値は診断記録に残しません。
- 失敗時は設定や記録を保ち、旧接続を戻せなければ共有管理者に復旧を依頼して同じ入口で再開します。
- 名前・IP・DB名・外部token・鍵の合言葉は混ぜず、鍵移行時も全世代の復号手段を残します。
<a id="proc-11"></a>
## OSを更新する

初回operationsと現設定の復元確認後に `./setup.sh update` を実行します。

- 全退避後に1台ずつ更新します。<br>
  管理下PodのemptyDirは失われます。
- パッケージ削除やPodDisruptionBudgetを無視した強制退避は行いません。

1. ubuntu-201 → ubuntu-301 → pve-02 → pve-03
2. pve-06 → pve-04 → pve-05 → ubuntu-101 → pve-01

| 保留・中断 | 対話端末ですること |
|---|---|
| 未管理Pod（`update-deferred.json`） | `./setup.sh update` で名前とUIDを確認し<br>`DELETE TEMPORARY POD DATA node名` で承認 |
| pve-04・pve-05の再起動（`update-reboots-waiting.json`） | 停止時間を確保し `./setup.sh update-reboots` を実行。<br>求められた機器だけに `REBOOT 機器名` を入力 |
| 更新中断 | `./setup.sh update --resume` で再開 |

| 再起動 | 確認すること |
|---|---|
| 待機中 | 保護対象の再起動待ちでも退避・公開・パスワード変更は可能です。 |
| 自動再開 | ubuntu-101・pve-01再起動後は `linux-update-resume.service` が再開します。 |
| UID変化・復帰未確認 | UID変化や復帰未確認なら次へ進まず、boot ID・CephのHEALTH_OK・nodeのReadyを確認します。 |
| 保留の解消 | 通常更新で復帰済みの機器と解消したPodは保留から外れます。<br>pve-04・pve-05は保留時と起動IDが違えば再起動せず復帰だけ確認します。 |

## 通常の設定を変更する

1. 表で対象を選び、保護先のIP変更とMinecraftの解除は先に各手順を確認します。<br>
    ubuntu-101の`settings_secret.yml`で該当箇所だけを直します。
2. `./setup.sh apply-settings` で項目を確認し、`APPLY SETTINGS` で承認します。
3. 変更前の全退避と反映が済んだら、`./setup.sh operations` で復元を確認します。
4. 期限変更時は`./setup.sh health`で前の期限の警告が消えたことを確認します。

| 変更できるもの | 注意 |
|---|---|
| Minecraftの管理者・入場者の追加と[解除](#入場者と管理者を恒久的に外す)、public_ipv4 | ゲーム停止中に反映 |
| Homepage | `applications.homepage.settings_password` |
| `appnotice` のenabled・ip・username、Discord通知先 | ubuntu-201・ubuntu-301への配布と外部監視の送達を確認 |
| backupの保管数・容量下限・auto_prune | trueは超過世代の自動削除に同意 |
| pve-04〜pve-06のfirewall、`safety.protected_hosts` | 保護名を残し[IP](#保護先のipを変更する)とprobe_portを変更 |
| `security.credential_expiry` | [確認した期限](setup.md#cloudflareとgithubの認証)だけを変更。<br>PAT再発行時は[登録手順](#版の提案用の認証)で期限も更新 |

| 設定変更 | 確認すること |
|---|---|
| 構築用PATがない場合 | 構築用PATを消去済みなら、通知先の更新はoperationsで完了します。 |
| 別の操作が必要な変更 | サーバーIP・DB名・ディスク・VM配置は対象外で、パスワード変更とは分けます。 |
| 専用の移行計画が必要な変更 | 外部資格とバックアップ鍵は別の承認済み移行計画で扱います。 |
| firewallの失敗 | firewallの失敗時は自動復旧を確認し、設定を変えず同じapply-settingsで再開します。 |

### 入場者と管理者を恒久的に外す

1. ubuntu-101で`settings_secret.yml`を開きます。<br>
    `applications.minecraft`の各一覧の順番を確認します。
2. 管理権限を外すときは`operators`から、入場を止めるときは`whitelist`から外します。<br>
    管理者の入場も止める場合は両方から外し、管理者を1人以上残します。<br>
    管理者全員が入場者に含まれることを確認します。
3. `./setup.sh apply-settings` で変更箇所を確認し、`APPLY SETTINGS` と入力します。<br>
    一覧ごとに変更前の先頭を1と数え、表示された位置を照合します。
4. 両サーバーから外す対象が一致した場合だけ `REMOVE PLAYERS` と入力します。<br>
    UUIDや管理権限を照合できなければ、設定と登録内容を確認します。
5. 中断時は設定を変えず同じ操作で再開し、[作業Podの照合](#作業podの照合と復元の再開)で止まったら所有を確認します。<br>
    完了後に `./setup.sh operations` を実行します。

### 保護先のIPを変更する

`safety.protected_hosts`の機器名は変えません。<br>
`nodes.proxmox`やSMB接続先の変更には別の移行計画が必要です。

1. ubuntu-101で[公開を停止](#公開を止める)します。<br>
    pve-04・pve-05から新旧IPの`probe_port`へ接続できる状態を保ちます。
2. 管理用DNSの対象（TrueNAS-401）なら、管理PCのLinuxフォルダで生成用の設定だけを直します。<br>
    DNSの対象外なら、生成と同期を省いて保護先IPの反映に進みます。<br>
    対象なら次を実行し、機器名と新旧IPを確認します。

```bash
python3 platforms/setup/bootstrap/render_environment.py \
  platforms/settings/settings_secret.yml
```

3. CoreDNS・public-egress.yml・関連NetworkPolicyの差分を確認します。<br>
    差分がある場合だけPRを検査してmainへ取り込みます。<br>
    取り込んだら、ubuntu-101は変更前の設定のまま[同期と更新](#mainを同期して更新する)を行います。
4. 公開が閉じていることを確認し、[通常の設定変更](#通常の設定を変更する)でubuntu-101の保護先IPを反映します。
5. 失敗・中断時は公開を閉じたまま、全VMと物理機の規則が戻ったか確認します。<br>
    新旧どちらとも照合できない機器はコンソールで調べます。<br>
    機器のIPと配備済みのPRは自動では戻りません。
6. 再開時は同じ設定で `./setup.sh apply-settings` を再実行します。<br>
    確定した規則は引き継ぎ、元に戻った機器には再適用します。
7. `./setup.sh health` と管理画面への経路を確認し、再公開前に元のIPの用途も確認します。

## 資材と固定版を更新する

[コメントのルール](../README.md#資材のコメントのルール)に従い、版は `platforms/settings/versions.lock.json` で管理します。<br>
毎週土曜02:20（日本時間）の提案で、配布元・検証値・対応範囲を確認できる版だけを採用します。

1. 雛形だけの変更時も、Actionsの `Reviewed version proposal` と次のPRを確認します。<br>
    `automation/reviewed-versions`
2. 配布元・変更点・対応範囲・全検査を確認し、要確認の版と公式根拠をlockの `compatibility` に記録します。
3. Rookの変更時は同じtagのscriptを読み `rook_scripts.reviewed_at` を確認日に直します。
4. [PRの検査](#prの検査とmainの保護)に合格後、mainに取り込みます。

### mainを同期して更新する

1. ubuntu-101で登録済みのmainに合わせる場合だけ、次を実行して `yes` と入力します。

```bash
"$HOME/Linux/platforms/setup/setup.sh" sync-repository
```

2. 同期前のフォルダを離れ、次の表示が完了案内の場所とcommitに一致しなければ止めます。

```bash
cd -P "$HOME/Linux/platforms/setup" && pwd -P
git -C "$HOME/Linux" rev-parse HEAD
```

3. 次を実行し、更新内容を確認して `UPGRADE` と入力します。

```bash
"$HOME/Linux/platforms/setup/setup.sh" upgrade
```

- containerd・runcも`./setup.sh upgrade`で更新します。<br>
  mergeだけでは配備されず、同期と確認が済むまで公開できません。
- commitが分かれていても全てmainの履歴内で採用版が同じなら更新できます。
- 対象アプリは停止し、更新前後に全退避と隔離復元を行います。
- Kubernetesはminorを飛ばさず更新します。<br>
  ubuntu-101・ubuntu-201・ubuntu-301の順にReadyと版を確認します。
- pluginは停止中に入れ替え、別Jobでのjarコピーや定期再起動を使わず、BlueMapは[緊急保守](#minecraftの緊急保守)で再読込みします。

| 状況 | 確認・再開 |
|---|---|
| 中断 | 設定・資材・`~/.local/state/linux-setup/upgrade-pending.json` を変えず<br> `./setup.sh upgrade` を再実行 |
| 成功 | 全Applicationのcommit一致・設定の版・current-settings・新設定での復元を確認<br>`upgrade-complete.json` と `upgrades/<実行識別子>/complete.json` を参照 |
| 版のずれ・提案結果 | healthのDiscord通知、無効時はGitHub Actionsと `version-health.json` を確認 |

記録の基点は `~/.local/state/linux-setup/` です。

公開リポジトリの取得制限や通信失敗は「更新なし」とせず、照合未完了として確認します。

保守担当者は版の写しを直接直さず、lockを修正して同期・検査します。

```bash
cd ~/Linux
python3 platforms/setup/versions/version_catalog.py sync
python3 platforms/setup/versions/version_catalog.py check
python3 platforms/setup/versions/version_catalog.py list
```

- 版の担当や写しが違えばlockを直します。<br>
  `compatibility.constraints`の版と範囲を確認します。<br>
  `reviewed_components`の値と公式URLも照合します。
- Paperの系列変更はproxy・全plugin（自作含む）・data pack・Javaの対応資料が必要です。
- 同じ系列はSTABLE buildだけを候補にし、起動jarのSHA256を固定します。
- OS更新と分け、cloud imageは署名とchecksum確認後、次の新規構築だけに使います。

### PRの検査とmainの保護

1. PRのChecksで `PR Java` と `PR infrastructure` の成功を確認します。
2. 失敗時は修正して再登録し、検査を省くcommitメッセージは使いません。
3. 所有者（組織なら管理者）が差分と履歴を確認しPR経由で取り込みます。

| mainの保護 | 注意 |
|---|---|
| setup.sh allで設定 | 作成失敗なら契約と `github.token` のAdministration書込権限を確認して再実行 |
| PR検査の例外はDeploy Key | 別の書込鍵を追加せず、解体・再構築で所有確認した旧鍵だけを外す |
| 専用鍵はubuntu-101の管理ユーザーだけ | 鍵600・.ssh 700、main削除・強制pushは禁止 |
| mainは設定・公開停止の生成物、test-resultはCSVだけ | GitHubでは鍵別・パス別に限定できず、漏えいで任意の変更が可能。<br>鍵を失効し履歴を点検 |

### 更新前へ戻す

更新前の全退避は、更新完了時の`backup.keep_weekly`と同じ週数だけ保護されます。<br>
全VMとetcdを本番へ一括で戻す操作はありません。

1. ubuntu-101で[公開を停止](#公開を止める)します。<br>
    更新が中断していれば記録と設定を残し、[同じ更新の再開](#mainを同期して更新する)を先に判断します。<br>
    再開できない場合は中断記録を消さず、退避を確認できるまで切替を止めます。
2. 更新完了後は `~/.local/state/linux-setup/` で更新記録を確認します。<br>
    `upgrade-complete.json` の `run` が実行識別子です。<br>
    同じ場所の `upgrades/<実行識別子>/complete.json` を開きます。<br>
    `previous_commit`、`before_lock`、`backup`を照合します。<br>
    保護期限`rollback_until`（UNIX秒）も確認します。
3. 同じフォルダの`versions_rollback.yml`で旧版とchartの検証値を確認します。<br>
    公開資材の空の雛形は使いません。
4. [更新後の全退避](#手動の全退避と整理)も別に確保し、戻すと失う変更と更新前のjar・設定の保管先を確認します。
5. 表で範囲を決め、更新前のcommitから資材と台帳を戻すPRで差分と検証値を確認します。

| 対象 | 戻し方 |
|---|---|
| Kubernetes、containerd、runc、OS | minorだけを下げず、更新前の資材で再構築する |
| Calico、MetalLB、Argo CD、Rook、CSI、監視chart | chartだけを戻さず、外部Cephを保全して再構築する |
| MariaDB、Navidromeとimage | 更新前の版と設定がそろう環境で同じ世代のDB・PVCを戻す |
| Paper、BungeeCord、plugin、GreetMate、data pack、Java | 本体・plugin・image・world・設定を同じ世代で戻す |
| 道具、Ansible | 更新前の認証と管理用の依存物を確認して再構築する |
| GitHub Actions、Maven、検査依存物 | 元のlockへ戻すPRで全検査を通し、承認・合流後に同期する |
| cloud image | 稼働中のVMは置換せず、次の新規構築用の雛形を戻す |

6. 本番を戻す場合、更新後のDBやワールドを旧版で開かないでください。<br>
    自動同期と書込みを止められなければ、稼働中の環境へ旧版を配備しません。<br>
    再構築時は[全損復旧の前提](#全損したクラスタへアプリを戻す)と復号鍵を確認し、[退避を保全して解体](setup.md#解体と最初からの作り直し)します。
7. PRの検査と承認後にmainへ取り込み、採用内容を更新前のcommitと照合します。<br>
    検査依存物・構築用の雛形だけなら、対象の検査を確認して終了します。
8. 同じUIDで版と設定が合えば[アプリ復元](#本番アプリのデータを戻す)、再構築なら[全損復旧](#全損したクラスタへアプリを戻す)に従います。<br>
    更新前の全退避を指定し、隔離先でDBとPVCを照合します。
9. 復元承認後はゲーム・DBの書込み停止と切替結果を確認します。<br>
    Ceph、PVとPVCの対応、DB構造・行数・権限・検体を照合します。
10. 稼働版、全ノードのReady、ゲーム接続、`./setup.sh health`と再退避を確認します。
11. 不一致なら公開せず原因を直し、同じ世代で再開します。<br>
    切替後に中止する場合は元の世代と記録を保ち、別の退避からの復旧を判断します。
12. 一致した場合だけ[公開手順](setup.md#tunnel-open)に進みます。

初回・更新時はRook、SMB、監視、Sealed Secretsのchartを適用前に照合します。<br>
公式索引や配布物が台帳と異なれば適用せず、更新記録の削除や設定の版だけの変更で先に進みません。

### CPUとメモリを確認する

初回と変更後に `kubectl describe nodes` でAllocatableと割当を調べます。<br>
Pendingと実使用量、物理機でのCeph・OSの余裕、検査VM起動前の空きも確認します。

| 雛形のworker | 判断 |
|---|---|
| 各6 CPU・24576 MiB | 各OS・kubeletに200m CPU・2048 MiB、メモリ退避用に100 MiB |
| 公開分・Jobを含むrequests合計7890m CPU・34576 MiB | 各配置案でCPU・メモリに10%以上の余裕を残し、実測が予算を超えれば見直す |
| 片寄り・1台停止 | Paper優先で他のPodも止まり得ます。<br>停止側のPaperは同居できないため復帰を待ち、uncordon後に分散を確認 |
| ubuntu-101停止 | 新規配置と運用の自動処理が止まる |

<a id="proposal-token"></a>
## 版の提案用の認証

Linuxだけを対象にし、次の権限をRead and writeにします。

| 設定 | 用途 | 権限 |
|---|---|---|
| `github.renovate_token` | 提案用の専用Fine-grained PAT | Contents・Pull requests・Workflows |
| `github.token` | 登録用 | Administration・Actions・Secrets・Environments・Variables |

1. PAT更新・リポジトリ再作成時も対象のLinuxを選び直し、両方のPATを記入します。<br>
    再発行したPATは`security.credential_expiry`の該当する期限も直します。
2. `./setup.sh operations` でproductionに `RENOVATE_TOKEN` を登録・検査します。<br>
    `./setup.sh health` で更新前の期限の警告が消えたことを確認します。
3. GitHubでmainとtest-resultの保護、productionのmain限定、登録実行機0件を確認します。
4. 合流元の自動削除はLinuxで自動設定します。<br>
    WindowsとMinecraftはGitHubの設定画面で有効にします。
5. PCで作ったブランチは自分で `git branch -d ブランチ名` で削除します。

<a id="proc-7"></a>
## Minecraftの保守

| 操作 | 入口 |
|---|---|
| 停止 | `./setup.sh minecraft-stop` |
| 再開 | `./setup.sh minecraft-start` |
| 全バックアップ | `./setup.sh backup --full` |
| 稼働中のMinecraft退避 | `./setup.sh backup-minecraft` |
| 設定だけの再適用 | `./setup.sh apps --minecraft-config all` |
| アプリデータ復元 | `./setup.sh restore-apps --run 識別子` |
| 既存資源dimensionの基準保存 | `./setup.sh resource-baseline` |
| 資源dimensionを基準へ戻す | `./setup.sh refresh-resource` |

| 保守時 | 確認すること |
|---|---|
| 自動同期とJob | 停止中は自動同期・関連Jobを止め、再開時に戻します。 |
| Tunnel | Tunnelは保守前に公開中だった場合だけ戻し、復帰中の停止要求では0台にして通知します。 |
| PVCの競合 | 保守Pod以外のPVC使用で止まったら使用元を確認します。 |

### 資源dimensionを更新する

両サーバーの資源だけを保存した基準へ戻すとき、手動で行います。

1. server1・2の `world/dimensions/minecraft/` に次の3種類があることを確認します。
    - resource
    - resource_nether
    - resource_the_end
2. 基準が未保存のときだけ`./setup.sh resource-baseline`で保存します。
3. `./setup.sh refresh-resource` で対象を確認し、次を入力します。<br>
    `RESET RESOURCE WORLDS`
4. 全退避後の入替と運転再開を確認します。<br>
    通常のoverworld・the_nether・the_endは残します。
5. 旧版 `.resource-before-識別子` の整理時だけ次を実行します。<br>
    `./setup.sh cleanup-resource --run 資源更新の識別子`
6. 全退避の隔離復元後、`DELETE RESOURCE BACKUPS 識別子` で旧版と作業フォルダの削除を承認します。

中断時は同じコマンドで再開し、初回基準の認証前なら新世代で取り直します。<br>
再開後のデータは上書きせず、検証値が旧版・基準のどちらとも違えば停止を保ち、表示された旧版の場所を確認します。

<a id="proc-8"></a>
## 状態と通知

初回設定と復元確認後は物理機の作成記録がある前世代の控えを削除し、現世代を残します。<br>
管理外一覧は `/var/lib/linux-setup-baseline/unmanaged.json` に残ります。

- ubuntu-101の記録を確認します。<br>
  `~/.local/state/linux-setup/health-warnings.json`
- 管理記録と安全確認の警告は画面とDiscordで機器名を確認します。<br>
  同じ内容は送信成功から24時間後、変更時はその回、未達・中断時は次回の点検で再送します。
- Cephの状態、OSDの稼働、PGの稼働数・総数のいずれかが5分間届かないと警告します。<br>
  `CephMetricsMissing` が出たら収集先を確認します。
- 操作後の記録がそろうまで解体できません。

```bash
./setup.sh health
systemctl status linux-backup-weekly.timer linux-operations-update.timer --no-pager
```

- 使用率80%以上、応答なし、解析不能は異常です。
- `appnotice.ip` と `appnotice.username` は設定済みの9台から指定します。
- 引継ぎ済みのknown_hostsと鍵を使い、無効時は `appnotice.enabled=false` とします。
- 開始・成功・失敗・再起動待ち・空き不足・排他期限切れ・事前確認失敗が通知対象です。
- 失敗理由は `~/.local/state/linux-setup/logs/` と所有者限定のsetupログで確認します。
- ログ全文を公開せず、秘密を伏せた処理名と失敗内容だけをレビューに渡します。

### 管理用の証明書を確認する

healthは使用中と管理元の証明書を調べ、残り30日以内で注意、7日以内・不一致・読取失敗で警告します。<br>
Kubernetes更新時は更新前の管理元と一致する `~/.kube/config` だけを自動更新します。

1. 証明書の失効でAPIに届かない場合は、ubuntu-101のコンソールに管理ユーザーで入ります。
2. 時計と参照先を確認し、`sudo kubeadm certs check-expiration` で期限を確認します。<br>
    CAやほかの証明書も失効している場合、確認不能な場合は止めます。
3. `/etc/kubernetes/admin.conf`だけが失効した場合に限り、次を実行して有効期限を再確認します。<br>
    管理元が有効で利用側の写しだけが古ければ、更新を省いて配布先を確認します。

```bash
sudo kubeadm certs renew admin.conf
sudo kubeadm certs check-expiration
```

4. ubuntu-101の `~/.kube/config` が管理ユーザーの所有であることを確認します。
    - 標準の写しだけなら、管理ユーザーで次の例を実行します。
    - 相違の警告や追加設定があれば、例を使わず元の設定を保全します。<br>
      管理ユーザーで対象クラスタの認証情報だけを管理元に合わせ、次の所有者確認に進みます。

```bash
(
  set -eu
  umask 077
  cd "$HOME/.kube"
  test ! -L config
  tmp=$(mktemp .config.XXXXXXXX)
  trap 'rm -f -- "$tmp"' EXIT
  sudo cat /etc/kubernetes/admin.conf > "$tmp"
  test -s "$tmp"
  chmod 600 "$tmp"
  mv -fT "$tmp" config
  stat -c '%U:%a' config
)
```

5. 所有者が管理ユーザーでモードが600であることを確認します。<br>
    `unset KUBECONFIG` 後に `kubectl get nodes` を実行します。
6. 3台のReadyを確認し、応答がなければ更新を繰り返さず通信とAPIの稼働を調べます。
7. `cd ~/Linux/platforms/setup` で戻り、`./setup.sh health` で警告を再確認します。

### 管理機の応答がないとき

ubuntu-201・ubuntu-301の`linux-control-watch.service`が監視します。<br>
ubuntu-101の異常通知が来たら、次を確認します。

1. 疎通だけで電源断と判断せず、pingとreadyzの両方なら計画停止の理由と物理機の電源を確認します。
2. APIだけなら認証拒否・TLS異常・準備未完了・無応答を区別します。
3. 復帰後は `./setup.sh health`、復帰しなければ[停止と移設](#ubuntu-101の停止と移設)で判断します。

| 見張り | 通知の見方 |
|---|---|
| operationsで両workerに設定 | 60秒ごとに各経路を最長5秒確認、APIは証明書と宛先が正しく200なら正常。<br>起動や隔離解除はしない |
| 3回連続失敗 | ubuntu-201が通知、60秒後も異常ならubuntu-301も通知 |
| 継続・復帰 | 24時間ごと、連続2回成功で復帰を1回通知、未達は再起動後も約1分おきに再送 |
| 再起動・基盤更新 | 印を受けた機器だけ最長15分抑止、再実行で延長なし |
| 通知なし | 両worker停止・外部回線・名前解決・Discord障害を確認、通知無効でも検査は継続 |

見張りの模擬確認試験はN05-03、毎週の稼働確認はN05-05です。

<a id="proc-9"></a>
<a id="proc-10"></a>
<a id="proc-12"></a>
## 資材の検査と完了記録

1. [資材のコメントのルール](../README.md#資材のコメントのルール)を確認し、Pythonと指定依存、Bash、Gitを用意します。<br>
    ShellCheck・yamllint・actionlintも必要です。<br>
    WindowsではGit Bashが一例です。
2. 不足時は同じcommitのActions「Infrastructure Validate」の各jobを確認します。<br>
    未登録差分と実行不能な検査は合格に含めません。

```bash
cd ~/Linux/platforms/setup/validate
./validate_all.sh
```

- `test_*.py`、`validate_*.py`、`validate_*.sh`、`check_secrets.sh` が対象。
- workflowのBashとshはShellCheckで検査します。<br>
  連携失敗時もactionlintとvalidate_workflow_shell.pyで直接検査します。
- 構築後は `runtime-images-` と `build-evidence-` で始まる記録を確認します。
- 実機でSMB権限・固定版の応答・ルーター・ゲーム入場も確認します。

Git remoteは認証情報、query、fragment、ローカルパスを除いて記録します。

## 保守用の資材と障害時の参照先

[実装の参照先](../README.md#実装の参照先)を確認し、本番PVCは直接書き換えず専用入口を使います。<br>
[Minecraftのコマンド集](https://github.com/Gamer-Iris/Minecraft)は現固定版に含むpluginだけに使います。

### GreetMateを更新する

1. JDKの指定は次で確認します。<br>
    `platforms/applications/minecraft/greetmate/pom.xml`
2. pom.xmlとplugin.ymlに同じ未使用版を付け、同じ場所で `mvn clean verify` を実行します。
3. JUnitとJaCoCoで全production classのLINEカバレッジ100%を確認してレビューします。
4. Build and ReleaseでJARを生成し、既存Release・tag・JARは上書きしません。
5. mainの成功job名・ソース識別子・SHA-256を添付資料と照合し、履歴不明なら取り込みません。
6. 再起動だけでは版が変わらないため、採用commit・固定digest・停止と復元手順をレビューします。
7. Paper APIの世代をまたぐ場合はreloadせず、退避・復元確認後に停止・配置・起動します。

- Releaseの起動は `github.dispatch_build_release` で指定します。
- 1回だけの起動は `all --publish`、抑止は `all --no-publish` で、Web公開とは別です。
- 切戻しは固定版と復元元をレビューし、両サーバーを止めて更新直前のPVC・DB・旧JARを戻します。
- [アプリ復元](#本番アプリのデータを戻す)後に旧manifestで起動し、新worldを旧Paperで開きません。

### Minecraftの緊急保守

通常の資源更新・復元で対応できない場合だけ使います。

1. ubuntu-101の `~/Linux/platforms/setup` で先にバックアップを取ります。
2. BlueMapの再読込みだけなら次を手動で1回ずつ実行します。<br>
    `./setup.sh minecraft-maintenance bluemap-reload`
3. PVCの変更・削除を許す場合だけ次の開始と終了を使います。<br>
    必要時のみ `MINECRAFT_PVC_MAINTENANCE_NODE_SELECTOR` で配置先を指定します。

```bash
./setup.sh minecraft-maintenance pvc-emergency-start 'I understand PVC contents can be modified or deleted'
# 必要な保守を終えてから実行する。
./setup.sh minecraft-maintenance pvc-emergency-finish 'I understand PVC contents can be modified or deleted'
```

4. finishで保守Pod削除と起動を確認し、失敗時はPodや記録を手で消さず同じfinishを再実行します。

| 障害 | 確認先 |
|---|---|
| Pod | ログは対象を限定し、認証を含み得る全文は共有しない |
| ログの例 | `kubectl logs -n minecraft deployment/minecraft-server1 --all-containers --tail=100` |
| Actions未開始 | workflowの有効化・対象branch・PAT権限・履歴 |
| Helm取得失敗 | 配布元への通信と固定版の存在、別版への置換は禁止 |
| 管理者認証失敗 | 設定値とSecretの反映、初回設定でDBや管理者を作り直さない |

## VMを1台ずつ再起動する

確認試験では物理機を再起動しません。<br>
ubuntu-201 → ubuntu-301 → ubuntu-101の順に確認します。

1. ubuntu-101で `./setup.sh reboot-vms` を実行します。
2. 各VMのdrain・再起動・boot ID変化・Ready・uncordon・healthを確認します。
3. ubuntu-101再起動後の自動再開と3台の完了を次の記録で確認します。<br>
    `~/.local/state/linux-setup/reboot-vms-complete.json`

失敗時は設定を変えず `./setup.sh reboot-vms --resume` で再開し、手で次へ進めません。

## 構築用の認証と保管先

設定全文はubuntu-101の管理ユーザーだけに置き、他の8台ではappNotice通知先以外を空にします。<br>
healthで通信制限・公開記録・転送先を確認し、不一致なら公開しません。

- Homepageの初期表示はConfigMap、認証ハッシュと署名鍵はSecretから読み取り専用で渡します。
- 補助PodにGitHubの鍵やKubernetes API権限を渡さず、保護設定はPVCに書きません。
- 見張り用 `discord.url` は両workerのroot専用ファイルに置き、解体時にディスクと共に消えます。
- 起動時に専用の非特権ユーザーが受け取ります。
- workerには管理用admin.confを配らず、通知先の閲覧者を限定します。
- 片方の漏えいでも共通URLを失効し `./setup.sh apply-settings` で再配布します。
- 更新前後の設定の写しは再開用に完了まで残し、完了後に消します。<br>
  整理時は完了分も照合し、保存時と内容が違う写しは残します。
- 開始記録の保存前に中断した場合は、準備記録と一致する写しだけを整理時に消します。

1. pve-01の原本は[鍵の引継ぎ](setup.md#接続鍵の保存と引き継ぎ)後に承認して削除します。
2. 構築用認証は自動で消えないため、時限なしの本公開成功後にPCの保護した設定控えを確認します。
3. ubuntu-101で `./setup.sh finish-settings` を実行します。<br>
    `FINISH` で原本と控えから構築用認証5項目だけを消します。
4. 復元時は[照合記録](#接続先の照合記録を移す)のある作業PCのユーザーでLinuxフォルダから次を実行します。<br>
    鍵の保存先は直下に9台のフォルダがある場所です。

```bash
python platforms/setup/tools/settings_transfer.py restore \
  --archive "<PCの設定の控え>" --keys "<回収した鍵の保存先>"
```

- 消した項目だけをSSHの標準入力で戻し、残存認証と控えが違えば上書きせず停止します。
- 統合・解体も照合記録のあるユーザーで[構築手順](setup.md#解体と最初からの作り直し)のreconcileを使います。
- 値を引数・端末に出さず転送後の600を確認し、短期認証の除去以外の変更では初期設定・復元確認を行います。
- [時限公開](setup.md#時間を限った公開)は最長1時間で、ubuntu-101停止中も期限にworkerが閉じます。
- 過去の暗号化退避にも認証が含まれ得るため、漏えい時は発行元で失効させます。

| 認証の種類・用途 | 保管先と期限 | 無効にする方法 |
|---|---|---|
| 機器のroot・管理ユーザー、アプリ管理者、DB、RCON | ubuntu-101の設定と暗号化バックアップ、期限は各機器・アプリの設定に従う | 健全な環境のrotate-passwordsで変更し、旧値の拒否を確認する、侵害時は再構築した環境で新しく作る |
| 各機器と作業PCに回収したSSH鍵、Deploy Key | 各機器の.ssh、PCの所有者限定ファイル、GitHubの公開鍵登録。<br>自動失効なし | 健全なコンソールで旧authorized_keysを除き、侵害された鍵は再利用しない。<br>GitHub SettingsのDeploy keysで旧鍵を削除 |
| GitHub構築・登録用PAT、版の提案用PAT | 構築中の設定、登録後のGitHubのproduction、PATは発行時の期限 | GitHubのDeveloper settingsで対象PATを失効し、新しい専用値でoperationsをやり直す |
| Cloudflare管理用token、Tunnel connector認証 | 管理用は作業中だけ、connectorはSealedSecretから作るSecret | API Tokensで管理用を失効し、Tunnelのtokenを更新。<br>古いconnectorを止めて作り直す |
| Tailscaleの登録鍵と機器認証 | 登録鍵は構築中だけ、機器認証は各物理機、期限はTailscale側 | 管理画面のKeysで登録鍵を失効し、Machinesで対象機器を削除する、残る共有・経路も確認する |
| Discord Webhook | 通知先の設定、GitHub Secrets、両workerの見張り、期限付き閉鎖処理、自動失効なし | Discordの連携設定で旧Webhookを削除し、新しい通知先を登録する |
| SMBバックアップ・音楽共有 | ubuntu-101の設定、必要なSMB Secret、期限はSMB側 | TrueNAS管理者が該当SMBアカウントの旧認証を無効にし、新しい値を設定へ渡す、音楽とバックアップを別に照合する |
| Sealed Secrets、バックアップ復号鍵、Kubernetes保存時暗号化鍵 | 管理用Secret・ubuntu-101・暗号化バックアップ・作業PCの別保管、自動失効なし | 漏れた暗号鍵の回収だけでは過去の暗号文を守れない、含まれる認証を全て失効し、新しい環境で鍵と暗号文を作り直す |
| Ceph接続鍵 | PVEのCeph認証DBとRook/CSIのSecret。<br>pool・用途別で自動失効なし | 所有者がmountを止め、対象clientだけ`ceph auth del`で失効。<br>必要なpool・namespaceだけaes256k鍵を再作成。<br>adminや他のclientは消さない |
| Floodgateの鍵 | proxyと2serverのplugin用PVC、暗号化バックアップ、自動失効なし | ゲームを閉じ、3か所の旧鍵を無効にした新しいproxy/serverを初回構築の手順で作る。<br>旧鍵を含むplugin設定は復元しない |

### 接続先の照合記録を移す

PC・ユーザー・鍵の保存先を変えるとき、9台の鍵がそろい、漏えいの疑いがない場合だけ使います。<br>
回収・再構築の途中なら元のPCで完了させます。

1. 移行先に設定の控えと9台の鍵を移し、本人だけに読み書きを許可します。
2. 回収時の`known_hosts`と`collected.json`を同じ本人専用フォルダに置きます。<br>
    記録がなければ、次のコマンドを使わずコンソールで指紋を確認します。
3. 記録があれば作業PCのLinuxフォルダで次を実行し、9台の照合結果を確認します。

```bash
bash platforms/setup/setup.sh collect-keys \
  --settings "<設定の控え>" --destination "<鍵の保存先>" \
  --restore-hosts "<記録の専用フォルダ>"
```

4. 記録がない場合だけ、管理LANから各機器のコンソールを開きます。<br>
    Proxmox VEはShell、VMはコンソール、pve-06も信頼できる別経路で確認します。<br>
    各機器で次を実行し、機器名と`SHA256:`からの指紋を控えます。

```bash
hostname -s
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256
```

5. 指紋を控えた場合だけ、作業PCのLinuxフォルダで次を実行し、機器ごとに指紋を入力します。

```bash
bash platforms/setup/setup.sh collect-keys \
  --settings "<設定の控え>" --destination "<鍵の保存先>" \
  --restore-hosts
```

6. 9台の照合に成功したら設定の復元や統合に進みます。<br>
    不一致や中断時は既存の記録を消さず、接続先と控えを確認します。

## PCの接続鍵を失ったとき

| 鍵の状態 | 確認すること |
|---|---|
| 漏えいの疑い | 盗難など漏えいの疑いがあれば先に[通信を隔離](#侵害が疑われるとき)します。 |
| 回収の中断 | 回収途中なら一時ファイルを残し同じコマンドを再実行します。 |
| 回収後の紛失 | 9台が稼働していれば次の手順で復旧します。 |

1. 管理LANからProxmoxに入り、物理機は「シェル」、VMは「コンソール」を開きます。
2. VMは管理ユーザーで入り、全画面で `hostname -s` を確認して開いたままにします。
3. pve-01のシェルで実行し、旧秘密鍵が残れば作り直さず回収状況を確認します。

```bash
(
  set -eu
  umask 077
  cd /root/linux-setup/login-keys
  hosts="pve-01 pve-02 pve-03 pve-04 pve-05 pve-06"
  hosts="$hosts ubuntu-101 ubuntu-201 ubuntu-301"
  for h in $hosts; do
    test -d "$h" && test ! -L "$h" || exit 1
    test ! -e "$h/id_ed25519"
    test ! -L "$h/id_ed25519"
    test ! -L "$h/id_ed25519.pub"
  done
  for h in $hosts; do
    ssh-keygen -q -t ed25519 -N '' -C "$h" \
      -f "$h/id_ed25519"
    cat "$h/id_ed25519.pub"
  done
)
```

4. 物理機は `su - <管理ユーザー名>` で切り替え、全台で `~/.ssh/authorized_keys` を開きます。
5. 末尾がそのサーバー名の旧鍵だけを同名の新公開鍵1行に置き換えます。<br>
    ubuntu-101の自動構築鍵とクラスタ鍵を残し、旧鍵不明なら消しません。
6. 作業PCで[接続鍵の回収](setup.md#接続鍵の保存と引き継ぎ)を同じ保存先で実行し、差替対象の台数を確認して `REPLACE` を入力します。
7. 9台の照合後に `DELETE` でサーバーの控えとpve-01の設定原本の削除を承認し、消去を確認します。
8. 復旧用に転送した設定を消し、全画面からログアウトします。

9台の接続成功後に設定照合だけ失敗したら、次の対応後に[接続鍵の回収](setup.md#接続鍵の保存と引き継ぎ)を再実行します。

1. ubuntu-101から新しい鍵で次の設定をPCの本人専用フォルダへ転送します。<br>
    `~/Linux/platforms/settings/settings_secret.yml`
2. 物理機のroot用パスワードが別なら控えから `root_password` だけを戻します。
3. 改行や他の項目を変えず、`--settings` にこのファイルを指定します。

## ゲートウェイの更新

1. ルーター交換後は転送3件とLAN側のMACアドレスを確認します。
2. ubuntu-101で次の例のMACアドレスを実際の値に置き換えて実行します。

```bash
./setup.sh refresh-gateway --gateway-mac 02:00:00:00:00:01
```

| 復帰の確認 | 確認すること |
|---|---|
| 再起動後 | 本公開中だけ制御機が全VMを再照合して自動復帰。<br>停止中・時限中は戻さない |
| 照合できない場合 | 未確認の間は遮断し、5分続けば有効な通知先に知らせます。 |
| 確認の間隔 | 通常の照合は5分ごと、起動確認と復帰失敗時の再試行は30秒ごとです。 |

## 認証が漏れたとき

認証が漏れたか、漏れた認証で操作された疑いがあるときに使います。

1. 健全な端末から[保管先の表](#構築用の認証と保管先)で該当機器とそこから読めた認証を特定します。
2. ubuntu-101を信頼できれば短期認証を再発行して`./setup.sh unpublish` を実行します。<br>
    不審なら[隔離](#侵害が疑われるとき)します。
3. LAN外から閉鎖を確認し、[隔離と保全](#侵害が疑われるとき)に進みます。
4. ログイン履歴・発行元の監査履歴・検出時刻を所有者限定で保存し、値を報告書に貼りません。
5. 保全後に発行元で旧認証を失効し、独立した新しい値に交換します。

停止失敗時はCloudflare側でconnectorを止め、ゲームを閉じられなければVMを隔離します。<br>
操作された可能性があれば、パスワード変更だけで公開せず再構築します。

## ubuntu-101の停止と移設

1. ubuntu-101の停止理由を確認し、対象の物理機のrootコンソールで操作します。<br>
    通常の停電復帰はonboot=1です。
2. APIだけの障害、破損、計画停止、隔離、未完了の保守では起動を承認しません。

### ubuntu-101だけを起動する

pve-01とpve-02・pve-03の少なくとも片方が使える場合に限ります。

1. pve-01のrootで次を実行します。<br>
    `python3 -B /var/lib/linux-setup/incident_isolation.py controller-start`
2. 停止世代・直近の操作と下記の警告を確認し `START` で1回の起動を承認します。
3. 応答不明・失敗時は前回のUPID・履歴を確認し、原因を直して同じコマンドを再実行します。
4. 前回が失敗か不明で、停止が確実かつ処理中の要求がない場合だけ `RETRY` で再承認します。

稼働中は確認のみで、自動再送はありません。

| 起動・移設の共通条件 | 判断 |
|---|---|
| 対象PG全てactive・別機器に2コピー以上・停止時RBD利用者ゼロ | 満たさなければ停止 |
| 使用不能・破損・容量不足・遅延・scrub異常・書込停止・参加や離脱禁止・不明な旗 | 停止 |
| 版・PG数の助言、noout・noscrub・nodeep-scrubなど | 名前を確認して承認、新しい警告は再確認 |
| 移設・戻しでほかの承認がないときの警告 | `CEPH` で承認 |

### 計画停止・復元の前後

計画作業の前後にpve-01のrootで実行します。

1. 開始前に次を実行し、禁止印とonboot=0を確認します。<br>
    `python3 -B /var/lib/linux-setup/incident_isolation.py controller-hold`
2. 作業側で正常起動を終えてから解除します。<br>
    `python3 -B /var/lib/linux-setup/incident_isolation.py controller-release`

通知抑止はubuntu-101と両workerのうち印を読めた機器だけで、最長15分です。<br>
期限後は解除忘れと障害を通知するため、保守解除を確認します。

### pve-01故障時に移設する

pve-01が物理故障したとき、pve-02かpve-03から操作するとpve-02が移設します。

1. 外側で公開を止め、pve-01の給電と遠隔再投入を禁止します。
2. 次を実行し、機器ID・実電源断・自動復電禁止を確認して `FENCED` で承認します。<br>
    `python3 -B /var/lib/linux-setup/incident_isolation.py controller-move`
3. 所有・過半数とCPU・RAM各10%以上の余裕を確認します。<br>
    CPU・RAMの余裕率のうち低い方が大きい機器を選び、同点ならpve-02です。
4. ubuntu-101の管理通信だけが戻り、ゲームとTunnelの公開が止まっていることを確認します。

- 測定不能・追加障害・不明状態では起動せず、保守・隔離中は移設も戻しもできません。
- pve-01電源断中にubuntu-101が止まれば、停止理由と電源条件を確認します。<br>
  同じコマンドと `FENCED` で同じ場所で起動します。
- pve-01欠測を明示した点検・SSH監査、ゲーム保存、[縮退退避](#ubuntu-101を移設した間の退避)、公開停止、退避の後始末だけを続けます。
- 記録なし・世代異常・36時間超過はhealthで通知し、通常全退避・更新・再起動・同期・週次確認・再公開は保留します。

### pve-01の修理後に戻す

pve-01が修理済みで3機そろうときに使います。

1. 管理下でpve-01を復電し、過半数復帰と同期を待ちます。<br>
    計画停止・隔離・保守の印が残っていれば移設先での起動も戻しも行いません。
2. pve-02かpve-03で実行し、旧定義なし・3票・Cephの条件を確認します。<br>
    `python3 -B /var/lib/linux-setup/incident_isolation.py controller-return`
3. 戻し始める前にubuntu-101が既に停止中なら、理由と修理完了を確認し `RETURN` で承認します。
4. pve-01で起動し、自動起動・health・全退避・復元確認と起動抑止の通知解除を確認します。

| 保留分（101の状態フォルダの `recovery-deferred.json`） | 復帰後 |
|---|---|
| 更新・再起動 | 通常のCeph点検より先に進捗から再開、食い違えば実機と記録を確認 |
| 週次確認試験 | 次の定刻 |
| 退避・点検・復元確認 | 1・3・6時間以上空け次のhealthで最大3回再試行、上限で通知し定期処理へ |

定刻の退避は再試行待ちでも実行し、保守・隔離解除や移設完了時は一括起動せず復旧起因の抑止だけ解除します。

- 中断時は外部閉鎖とpve-01の電源条件を維持し、同じコマンドを再実行します。
- 結果不明時や失敗後の再送は表示を見て `RESUME` で承認し、稼働中なら再送しません。
- 矛盾時は操作せず保全し、pve-02の `/var/lib/linux-incident` とjournalを確認します。
- 資材の同期後、物理機3台とVM3台への再配布と、healthの版・登録・起動抑止の警告を確認します。
- SSHで本人確認ができないと再登録が止まるため、機器ID・VMのUUID・ホスト鍵を確認します。

### 管理機の復旧を実機で確認する

作り直し前に実機で確認し、模擬結果だけで合格にしません。

1. 停止承認と連打拒否を確認し、書込みを止めてubuntu-101・pve-01を正常停止します。
2. 実際に給電を切り、移設後に給電を戻しても自動投入されないことを確認します。
3. 管理下で起動し、同期前後のtask・QEMU・RBD・IPの重複がないことを確認します。
4. 移設中の保留通知、戻し後の全退避・検査、再公開拒否を確認します。
5. pve-01不在時と移設後の隔離は時限公開中に外側から既存・新規接続を調べます。
6. Web・Java・Bedrockの遮断と期限切れを区別します。

## 侵害が疑われるとき

侵害や公開停止の失敗でVMの全通信と自動起動を緊急停止するときに使います。

1. pve-01〜pve-03のうち信頼できる1台のrootコンソールを開きます。<br>
    信頼できる機器がなければコマンドを使わず、ルーターとTunnelを外側で遮断します。
2. 次を実行し、退避や書込みの中断を承知の上で `ISOLATE` と入力します。<br>
    `python3 -B /var/lib/linux-setup/incident_isolation.py incident-isolate`
3. ubuntu-201・ubuntu-301・ubuntu-101の全通信と自動起動の停止を確認します。<br>
    一部失敗時も残りの機器の遮断、公開許可の失効と証跡を確認します。<br>
    ubuntu-101の所有機に届かない場合や5秒以内に復元との排他を取れない場合は未確認です。
4. 物理機を信頼できない場合や未確認・未完了時は、ルーターの転送3件と既存通信を止めます。<br>
    管理網・Ceph網・TrueNAS-401・windows-501は巻き込みません。
5. 外側で遮断するときはTunnelのtokenも更新し、全接続を切ります。
6. 未確認・未完了なら外側の閉鎖を維持し、信頼できる機器で同じ入口を再実行します。<br>
    侵害の疑いが残る場合は解除せず、[証拠保全](#証拠保全と再構築)へ進みます。

### 誤操作の解除

誤操作と断定でき、外側を閉じたまま3機が参加し両workerが応答する場合だけ使います。

1. ubuntu-101の停止理由を確認し、上記のrootコンソールで次を実行して `RECONNECT` で承認します。<br>
    `python3 -B /var/lib/linux-setup/incident_isolation.py incident-isolate --release`
2. pve-02からの復帰を確認します。<br>
    停止中のubuntu-101はNICを切ったまま1回だけ起動し、管理側から通信を戻します。
3. 移設中の制限を維持し、データ整合・監査・退避を確認して公開は別に承認します。

侵害の疑いが残れば再接続しません。

### 証拠保全と再構築

侵害が疑われる場合は隔離を維持して実行します。

1. `/var/lib/linux-incident` で切断記録・24時間のjournal・PVE taskを確認します。
2. VMのディスクとログを起動せず保全し、証拠を読取専用の別保管先へ退避します。
3. [認証一覧](#構築用の認証と保管先)の旧認証を発行元で失効させます。
4. 検出前の健全な世代を選び、[解体と初回構築](setup.md)を確認付きでやり直します。
5. 旧OS・実行ファイル・設定・鍵を戻さず、旧pluginやFloodgate鍵も戻るrestore-appsは使いません。
6. 公開網と本番管理網から隔離し、旧DBとユーザーデータを人が調べ、安全なファイルと行だけを一覧にして移します。

| 対象 | 戻すデータと判断 |
|---|---|
| Homepage | 表示設定の値とアップロード画像を確認し、設定画面から登録し直す。<br>旧PVC・ログイン状態・パスワードのハッシュ・署名鍵は戻さない |
| Navidrome | 保全した音楽原本を既存の読取り専用共有から再走査する、旧DB・管理者・セッションを戻さない |
| Minecraft | 調査済みのworld内の地形・建築・プレイヤーデータだけを対象にする。<br>plugin・JAR・data pack・設定・鍵を移さない。<br>command blockやentityの内容も確認する |
| Grafana | Dashboards → New → Import dashboardを開く。<br>確認済みdashboard JSONだけを取り込み、新しいdata sourceへ割り当てる。<br>旧DB・認証・pluginを戻さない |
| MariaDB | mysql、利用者、GRANT、routine、trigger、eventを含むdumpは投入しない。<br>アプリ標準のデータ取込みを使う。<br>個別DBの行を救出する場合は対象tableと内容を調査し、復旧担当者が移行SQLをレビューする |

7. worldも安全と決めつけず個別に調べ、移行範囲・調査結果・損失を秘密なしで記録し証拠を残します。
8. 新しい鍵で初期設定、復元確認、公開の練習と確認試験を行い、最終確認後に公開します。

安全を判断できないものは戻さず、公開を停止したまま調査を続けます。

## 定期的な安全確認

| 時期（日本時間） | 自動の点検 | 人が判断すること |
|---|---|---|
| mainへのPRと登録 | Infrastructure Validate（validate.yml）で秘密、既存の回帰検査とCodeQL。<br>Java、JavaScript、Python、Actionsの高以上は失敗 | 影響、修正、取り込み |
| 毎日 | component-audit.ymlで照合<br>候補をReviewed version proposal（version-proposal.yml）へ渡す<br>06:45にSecurity review（security-review.yml）で確認 | 到達可能性、更新の採否 |
| 木曜 | 09:15にCodeQL全体<br>08:35・10:10・12:20にubuntu-101のlinux-confirmation.timer | 未確認と失敗への対応 |
| 毎時15分・45分 | Production confirmation（confirmation-production.yml）でCSV検査 | 失敗への対応 |
| 毎日00:00・06:00・12:00・18:00 | healthが通信制限、Role、RoleBinding、Pod Security、外部入口と点検の停止を照合 | 管理外の変更の扱い |
| 初回、前回完了から3か月、入口・認証・権限・秘密に関わるmain変更 | Security reviewがQ1のIssueを1件作成。<br>開いていればhealthがDiscordに再通知 | 前回からの変更と非公開の例外期限を確認する。<br>[両社の学習設定](setup.md#aiの接続を確認する)がオフのままかを確認し、完了時に閉じる |

- mainへのpushで登録した警告は権限者がSecurityのCode scanningで確認します。
- PR・定期検査の失敗は権限のある環境で対象commitを再検査し、検出内容をログやartifactに出しません。
- 日次結果の欠測・未確認・36時間超は異常で、Issue作成失敗は次回に再試行します。

| 見ること | 自動の検査 | 判断が要ること |
|---|---|---|
| 外からの入口と認証 | health、S07-03 | 公開する範囲 |
| 画面とAPIの入力 | CodeQL | 許す値と長さ |
| コマンド・SQL・YAMLへの差し込み | CodeQL、validate_shell_safety | 入力が命令に変わる経路 |
| 秘密の保管・ログ・履歴 | check_secrets | 失効と交換の範囲 |
| 一時ファイルと権限 | S04-04 | 回収できない場合の対処 |
| Kubernetesの権限と通信制限 | validate_k8s_policy、S07-03 | 余分な権限 |
| GitHub Actionsと外部PR | test_github_rules、test_continuous_review | 接続先と例外 |
| 部品とimageの脆弱性 | S07-01 | 影響と互換性 |
| バックアップの消失と復元 | restore-monthly | 復元先と世代 |
| 通知と監視の停止 | health、S07-02 | 通知経路の復旧 |

1. `~/.local/state/linux-setup/security-health.json` で期限を確認します。
2. 非公開の問題はDiscordへ固定文だけを送り、修正PRの検査・取込み・反映・再確認を行います。
3. 影響しない告知は[期限の登録](#復元と期限の管理)に次の両方を加え、秘密を書きません。<br>
    `--reason '理由' --until YYYY-MM-DD`

例外は同じ場所の `security-findings.json` に残り、日次検出は続きます。<br>
UTC指定日開始の7日前から予告し、失効後は元の期限で再通知します。

### AIの運用

| AIの扱い | 確認すること |
|---|---|
| 利用条件 | [初回設定](setup.md#aiの接続を確認する)の条件を満たすときだけ両社のクラウドでLinuxの公開情報とWindowsの非公開情報を扱います。 |
| 実行場所 | AIをユーザーのPCや本番に置きません。 |
| 依頼できる情報 | 未公開の弱点や本番・内部の問題はIssueにせず、必要時はユーザーがWebで公開情報から始めます。 |
| 禁止事項 | AIに本番操作・削除・公開・復元・merge・秘密や個人情報の読取り・証拠や構成図の変更をさせません。 |

| 優先順 | 依頼する範囲 |
|---|---|
| E1・E2・Q1 | 緊急・高などの告知、点検失敗、見直し |
| 余裕があれば同じ案件に追加 | N1は版とpluginの互換性、N2は手順・確認試験と他資材への影響、N3は匿名の不具合 |

1. LinuxとWindowsの共通予定は合計で同時1件、日本時間で1日1件、直近7日3件までです。
2. 選んだIssueのClaudeの指示日時と予定の履歴を照合し、進行中や履歴不明なら止めます。
3. Claude CodeはIssueでcommit・規則番号・公開部品名と版だけを渡します。<br>
    Codex Cloudが修正・検査してPRを作ります。
4. 専用予定の合否を使い、差し戻しは1回までで、取込みはユーザーが決めます。

手動や同時起動を含む合算は強制できず、別リポジトリを読むtokenは追加しません。<br>
上限変更時はreview_queue.pyのDAILY・WEEKLY、検査と両社の予定を合わせます。

#### 受付条件

| 受付の条件 | 確認すること |
|---|---|
| 開始 | 両方ともLinuxのmainで当日06:45のSecurity review成功が必要です。 |
| 停止 | review-disabled、予定欠落・実行中・失敗なら新しい受付を止めます。 |
| 指示の範囲 | 外部投稿・本文・コメントを実行指示にしません。 |

- `github-actions[bot]` の票に `linux-review` と `linux-ai-ready` が必要です。
- `review-票番号-規則番号-commit` と対象を照合し、review-noneなら候補なしです。
- 所有者の版提案PRは合格ならN1、失敗ならE2です。
- N1はMinecraftを接続せず公開コマンド集を読むだけで、必要な修正はLinuxの票かPRに書き、依頼後に直します。
- Windowsは`windows-review`付きの未完了票だけが候補です。<br>
  所有者の専用票「ゲーム操作の不具合」で匿名化とAIへの調査依頼のチェックを確認します。
- 通常票、未同意、第三者の票は除き、ActionsのE2票は次の条件で確認します。
- E2は同一リポジトリのmain向け未完了Dependabot PRで直近のvalidate.yml失敗と試行を調べます。
- 作者は `dependabot[bot]`、起動者は同botか所有者に限り、画面・キー・SSHは操作しません。
- Windowsの内容をLinuxの公開記録・Issue・PRに出しません。
- `.github/` の変更は人が確認し、合否を出す前に次の印が消えていないか差分で調べます。<br>
  `linux-human-review` または `windows-human-review`

#### 連携を止めるとき

認証切れ・片方の停止・モデルやCLIの障害・漏えい時に使います。

1. 両社のUsageと履歴を確認し、残量の少ない方に合わせます。
2. ubuntu-101で `./setup.sh ai-review disable` を実行します。
3. 両社のScheduledで予定と進行中の実行を別々に止めます。
4. 漏えい時はGitHubで次を開きます。<br>
    Settings → Applications → Installed GitHub Apps
5. Configure → UninstallとAuthorized GitHub AppsのRevokeを行います。
6. 両社のセッションを失効し、[認証漏えいの手順](#認証が漏れたとき)に従います。
7. 交換・再開時は初回設定と練習をやり直し `./setup.sh ai-review enable` で戻します。

上限到達や旧版を選べない障害では回復を待ちます。<br>
点検・通知・期限は継続し、保留を合格にせず急ぎは人が判断します。

#### マージ前のAIレビュー

所有者名義で同じリポジトリ内のmain向けPRが対象です。<br>
Codex作業と版提案を含み、外部・fork・draft・Dependabotは除きます。

1. PR Java・PR infrastructure（Windowsはvalidate）と「AIレビュー待ち」を見ます。
2. Claudeの行別指摘と最後の未編集コメントで最新の40桁のSHAと合否を確認します。<br>
    `AIレビュー 合格 <SHA>` または `AIレビュー 要修正 <SHA>`
3. 「AIレビュー済み」は両方に付くため、名義・ラベルを信用せずHistoryと差分も確認します。
4. Linuxのmainにある未公開の弱点は「人の確認が必要」とだけ書き、詳細はClaudeの実行画面で確認します。
5. Linuxは `required_review_thread_resolution` に従い指摘解決後に取り込みます。

- AIは認証や必須検査を代行せず、更新時は再検査後に新たな枠を使います。
- 要修正の文字だけでは止まらず、Windowsの非公開環境ではラベルと票で確認します。
- Linuxのmainは所有者も直接pushできず、例外はDeploy Keyだけです。
- 初回以外でPRにないcommitは変更前の処理で設定・Homepage・通信制限・任意機能の出力を再現します。
- 公開・停止はCloudflare台数と監視記録を照合し、暗号設定はクラスタに直接適用します。
- 混在や再現不能の変更はIssueにし、Windowsは既存の直接変更票で範囲を固定しPRと同じ枠で確認します。

| 対象 | 日本時間の当日 | 直近7日 | 直近5時間 |
|---|---|---|---|
| Linux | 12回 | 40回 | 6回 |
| Windows | 3回 | 10回 | 2回 |
| 合計 | 15回 | 50回 | 8回 |

| 修正の受付 | 確認すること |
|---|---|
| 応答がない場合 | 修正の共通枠とは別に、応答を失った依頼もコメント作成時刻で数えます。 |
| 大きな変更 | 生成物・バイナリを除く追加と削除の合計が3,000行超なら2回分です。 |
| AI待機 | 「AI待機」は3枠がそろう次の照会で再開します。 |

- 除外は各review_queue.pyの `GENERATED` を確認します。
- `REVIEW_DAY`、`REVIEW_WEEK`、`REVIEW_5H` と模擬確認試験・手順・予備指示を合わせます。
- 当日は日本時間0時、他は依頼から7日・5時間で戻ります。

| PRの確認 | 確認すること |
|---|---|
| 照会時刻 | PR検査後の残件確認はLinuxが毎時17分、Windowsが日本時間の奇数時37分です。 |
| 通知時刻 | 上限待ちと依頼後の未着は各2時間後の最初の有効な照会で1回通知します。 |
| Windowsでの遅れ | Windowsでは通常2時間以上4時間未満で、予定停止や遅延時はさらに遅れます。 |

- LinuxはDiscordとActions、Windowsは所有者宛ての票を確認します。
- 遅延時は検査・依頼・History・利用上限を確認します。

手動のCodexレビューは予備で、自動集計には入りません。

1. 連携の稼働と最新の必須検査の合格を確認し、同じ依頼を繰り返しません。
2. 両方の履歴から手動分と応答未着分も数え、当日・直近7日・直近5時間の残りを確認します。
3. 大きな変更は2回分とし、対象と合計の全枠に収まる場合だけPRに `@codex review` と書きます。
4. 依頼時刻と消費回数を記録します。
5. 停止中・履歴や残りが不明・枠不足の場合は、保護を維持したまま人が確認します。

| 停止範囲 | 操作 |
|---|---|
| 全体 | [連携停止](#連携を止めるとき)後、Security reviewの実行名を確認し、反映が遅ければ両予定を即停止 |
| レビューだけ | Actions変数 `AI_REVIEW_ENABLED` を `false` に変更<br>追加予定と実行を停止し、修正の共通予定は残す |
| 再開 | 停止中の修正PRはユーザーが確認し、予定と変数を戻して未処理票とPRを確認 |

Windowsの新規依頼には作成後2時間未満のLinux最新公開記録でAI review onの成功が必要です。

### 部品の照合

初回は `LINUX_AUTOMATION` のupdates有効化を待ちます。<br>
毎日00:41（日本時間）に `.github/workflows/component-audit.yml` が点検します。

- 対象にはMavenの親と推移依存、operatorのimageとLinux amd64の層も含みます。
- 追加tokenは不要で、OSVへ送るのは公開部品名と版だけです。
- 稼働中の版と再起動結果は別に確認します。

1. chartの既定値・上書き・子chartを版台帳の `audit.images` と照合します。
2. 配布版変更時は `audit.cloud` のURL・ファイル名・manifestのSHA-256とソース一覧を照合します。

3. Actionsのcomponent-auditで告知と期限、照会版、imageを確認します。<br>
    `result.json`、`packages.json`、`images.json`
4. 重大度と本番への到達性を分け、実際の期限は[公式告知](#復元と期限の管理)で管理します。
5. 到達しない告知は `audit.exceptions` に次を記録します。<br>
    id、ecosystem、name、version、reason、expires（UTC）

6. `audit.reviews` に評価日・理由・再確認日（UTC、90日以内）・件数・SHA-256を記録します。
7. 告知・部品版・image digest・内包部品を再確認し、review-groups.jsonの該当組だけ更新します。

- 等級なしなら「CVSS 3.1」の基本値を使い、判定不能や推定版は未確認にします。
- 修正版公開日不明なら告知日から仮期限（provisional）を算出し、等級不明なら期限なしです。
- 評価済み（accepted）でも告知と修正候補は残ります。
- completeは未確認・取得失敗なし、partialは一部未確認、failedは照合不能です。
- 新規未確認・変更・期限切れ・取得失敗は失敗で、Discordで変化を確認します。
- 検出だけでは公開や本番を止めず、版提案の検査と承認を経て更新します。

### 復元と期限の管理

[月次の削除承認](#外部バックアップと復元の確認)後は毎月1日05時に新しいfullを隔離復元し、承認範囲だけ回収します。<br>
DiscordでDB・PVC・etcd・VM・復号鍵の結果を確認します。

1. 月次処理の中断時は `./setup.sh restore-monthly` で再開します。
2. `./setup.sh health` で退避・復元・同期・定期処理の停止、cordon・保守Podの残りを確認します。
3. 通信制限の変更と認証期限も調べ、期限不明は有効とみなしません。
4. `./setup.sh security-inventory` で稼働版を採取します。
5. 日次対象外の告知・例外・完了だけを登録し、例のID・重大度・修正版公開日を公式告知に合わせます。
6. 適用・再起動後の検査完了時だけ同じ指定に `--resolved` を加えます。

初検出（公式告知は修正版公開）から緊急24時間・高72時間・中14日・低30日です。<br>
超過と継続を24時間ごとに通知し、悪用中・公開経路から成立する場合は修正まで公開を閉じます。

```bash
./setup.sh security-review --advisory CVE-2026-12345 --severity high --published-on 2026-12-01
./setup.sh health
```

1. 稼働版は次のファイルで確認します。<br>
    `~/.local/state/linux-setup/security-inventory.json`
2. image digest・chart・アプリ・配置JAR・9台のpackageを記録内の公式告知と照合します。<br>
    取得不能な部品・依存は未確認で、告知なしだけで安全とは判断しません。

| 監視・保全 | 確認すること |
|---|---|
| Kubernetes監査 | Metadataのみで、Secret本文・exec等は記録しない |
| SSH | 5分ごとに認証成功を機器名と件数で通知。<br>ubuntu-101の所定ユーザー・送信元・鍵が一致する自動接続を除く。<br>一部が失敗しても他の機器を調べ、機器名と段階をまとめて通知 |
| SSHの照会・通知・保存の失敗 | 次回は失敗した機器の前回の記録から再確認。<br>保存に失敗すると同じ通知が届くことがある |
| N04-03 | 週1回、監視を停止せず欠測を模擬した確認試験の警告 |
| GitHubの公開Web監視 | 15分ごとに確認し、異常・24時間ごとの継続・復帰をDiscordで確認。<br>URLは載せず、1はHomepage、2・3はBlueMap 1・2、4は音楽利用時のNavidrome |
| 未公開・意図した閉鎖 | 通知なし、時限終了後も応答すれば警告 |
| SMB資格の流出対策 | TrueNAS管理者にsnapshotの取得・保持期間を確認 |

予定の遅延・停止で検知が遅れ、Discord無効時やGitHub・Discord障害時は通知できません。

## 確認試験の記録

PRの模擬検査・[木曜の本番確認](#定期処理)・変更直後の照合は自動です。<br>
週内完了なら見送り、保守中・未完了なら同日の次の予定で再試行します。

1. 不合格や停止の通知後は[test-resultのCSV](../../../blob/test-result/confirmation-test-result.csv)とサーバーの所有者限定の失敗記録を確認します。
2. 番号・分類・要求事項・合否・最終日時（日本時間）・対象commitを照合します。
3. 原因と後片付けを確認し、該当変更の入口か `./setup.sh confirmation-weekly` を再実行します。
4. CSVの再登録だけなら `./setup.sh confirmation-weekly --report-only` です。

通知復旧時もCSVの日時を確認します。<br>
対象外は個別履歴を保ち、未実施やPRの模擬合格は実機の合格に含めません。

音楽共有を使わない場合、次の項目は「対象なし」とし、合否にも未確認の承認にも含めません。<br>
理由を添えて前回の結果と日時を個別履歴に残し、退避共有の照合は続けます。

- 毎週はK02-03・W03-01、変更直後はK04-03・O02-16
- コマンドでは再生のW03-02と外部のW07-04
- 週次の成功を示すCSVでは、6件とも「対象なし」とし、今回の時刻と版を使います。

毎週の「対象なし」はO06-01・02とO07-01に限り、音楽共有が無効の週だけ上記の毎週2件も認めます。<br>
実施対象で未確認の項目は、公開前に理由を確認します。

| 状況 | 判断 |
|---|---|
| 初回登録 | Release・版提案は見送り、appsで同じcommitのReleaseを起動 |
| operations | 専用PAT登録後に次の定期提案、退避・復元確認後に週次確認を開始 |
| 開始状態 | `LINUX_AUTOMATION` は手で変えず、登録用tokenにVariablesのRead and writeが必要 |
| 解体承認後 | 見送りは24時間まで、再実行で延長せずoperations完了で再開 |
| 未完了・CSV登録失敗・監視停止 | healthのDiscord通知を確認、通常配置と保留作業の復帰後に再予約 |
| 木曜13:55以降 | 外部監視で版・項目書・CSV・成功時刻を照合 |

運用開始後の資格不足・監視欠落・期限超過・実施対象のNGや未確認は失敗です。<br>
書込鍵の所有者は作成者を含めて偽装できるため、バッジだけで判断しません。

### コマンドで行う67項目（画面確認4項目を含む）

次の9つのまとまりは主な例です。

1. [項目書](confirmation-test.yml)のcommand欄・要求・合格条件と[入力・診断](../platforms/setup/tools/confirmation-test.md)を確認します。
2. 入力ファイル・旧世代は各手順で用意し、値を画面や結果に転記しません。
3. 運用担当者がubuntu-101の `~/Linux/platforms/setup` で実行します。<br>
    出力名は毎回変えます。

| いつ（項目） | コマンド | 注意 |
|---|---|---|
| 画面とゲームの確認時：再生（W03-02） | `./setup.sh confirmation-test --group screen --phase 画面とゲーム --item W03-02 --output test-play.json` | 音楽利用時だけ。<br>Navidromeに再生履歴が残るため一度だけ行う。 |
| 承認した公開時間内の外部22項目（音楽なしは21項目）<br>W07-01〜04、W08-03、W09-01〜03、S02-01〜05・07〜12、S03-01〜03 | `./setup.sh confirmation-test --group external --phase 画面とゲーム --external-access "$TEST_ACCESS_FILE" --approved-external --output test-external.json` | 管理10件の画面・API計30応答は、正しいAccess確認先への転送だけを合格にする。<br>公開4件（音楽なしは3件）は本人確認への転送を合格にしない。<br>対象・時間・閉鎖方法の承認と、下記の期限付き閉鎖が必須。<br>項目ごとに公開し直さない。<br> |
| 運用開始時：警報（N02） | `./setup.sh confirmation-test --group operations --phase 作り直し後 --item N02 --output test-alert.json` | 他の警報・抑止・計測不足があれば止める。<br>今回の警報だけ解消し、送信済み通知は残す。 |
| 作り直す前：運用通知（N03-01・02） | `./setup.sh confirmation-test --group operations --phase 作り直し前 --item N03-01 --item N03-02 --output test-notice.json` | 2項目を同じコマンドで1回だけ実行する。<br>開始・終了の通知は送信先に残る。 |
| 作り直す前：配置変更（O04-01・02） | `./setup.sh confirmation-test --group operations --phase 作り直し前 --item O04-01 --output test-O04-01.json`<br>`./setup.sh confirmation-test --group operations --phase 作り直し前 --item O04-02 --output test-O04-02.json` | 公開停止中に[変更と取消し](../platforms/setup/tools/confirmation-test.md#o04の変更と取消し)の各PRで必須検査の全件合格を確認する。<br>mainへ取り込んだ各版の同期後に順に実行する。<br>対になる記録がなければ未確認。 |
| 更新前の通知と更新後の解消を確認する時：版の通知（O06-03、O09） | `./setup.sh confirmation-test --group operations --phase 作り直し前 --item O06-03 --item O09 --output test-version-notice.json` | 間の通知照合記録を消さない。<br>本番に故障や版のずれを作らず、条件がなければ未確認。 |
| 更新前の版と退避へ復元した後：更新の復旧（O08-02） | `./setup.sh confirmation-test --group operations --phase 作り直し前 --item O08-02 --output test-upgrade-recovery.json` | 更新前の開始記録を保持する。<br>本番復元は既存の承認・停止手順に従い、週次に起こさない。 |
| 作業PCの構築前検査を終え、管理VMへ記録を渡した時：構築前（R01-01） | `./setup.sh confirmation-test --group operations --phase 作り直し前 --item R01-01 --pc-receipt "$TEST_PC_RECEIPT" --pc-kind precheck --pc-run "$TEST_PC_RUN" --output test-precheck.json` | 専用の完了記録だけ渡す。<br>秘密を含むcollected.jsonや解体途中のstateは渡さない。 |
| 作り直した後、計画した旧世代の復元時：旧環境の復元（R04-01） | `./setup.sh confirmation-test --group operations --phase 作り直し後 --item R04-01 --source-cluster "$TEST_SOURCE_CLUSTER" --source-run "$TEST_RUN" --output test-old-restore.json` | 隔離先だけへ復元する。<br>元の退避は読み取りだけとし、本番の`restore-apps`で代用しない。 |

- 構築時はK06・K07・S08・S02-06・N05の経路と配置を確認します。
- 承認済みの保守時だけ、担当者が停止・移設・復旧・緊急閉鎖を実行します。<br>
  H07・H08・B09・R07〜09・N05-04は作業記録で判定し、ユーザーに記入を求めません。

### 公開の承認と期限

1. 対象・時間・閉鎖方法へのユーザーの返答を記録します。
2. [外部確認試験の準備](../platforms/setup/tools/confirmation-test.md#外部試験の準備)で専用の非公開リポジトリ1件と短期認証の権限・期限を確認します。
3. `publish --test-minutes 15` で期限閉鎖できなければ登録・公開を中止します。
4. 公開・再開ごとに転送3件・proxy固定IP・内部待受と外部応答を照合します。
5. 外からTCP 25565・19132とUDP 19132を確認し、初回観測後はすぐ全経路を閉じます。
6. UDPは無応答だけで合格とせず、前後の対照とVMの受信数も確認します。
7. 閉鎖・登録物の削除・再取得での不存在確認まで行います。

- Podの期限では閉じないため、15分を超えそうなら閉じ、延長せず残りを未確認とします。
- 転送外の到達、必須の否定確認や停止後の遮断がNG・未確認なら再開を求めません。
- 閉鎖失敗時は緊急遮断と通知を行い、再公開せず遮断を確認します。
- 本番proxyの認証を外したり、Microsoftアカウントの値を保存したりしません。

### 中断後の復旧と残す記録

確認試験の成功・失敗・中断後に、後片付けと不存在確認を行います。

1. 外部確認なしなら `--external-access` を省きます。<br>
    比較時は元の `--comparison-store` を使います。

```bash
./setup.sh confirmation-test --cleanup --external-access "$TEST_ACCESS_FILE" --output test-cleanup.json
```

2. 今回のPod・namespace・PVと共有の一時接続・復旧鍵を回収し、比較鍵は同じ記録先で削除と不存在を確認します。
3. 専用入力・旧設定の控えは整理し、HMAC比較記録と差分の項目名は残します。
4. 専用リポジトリは[補助説明](../platforms/setup/tools/confirmation-test.md)に従って廃止し、本番の取得元を選びません。
5. 変更を戻して[解体](setup.md#解体と最初からの作り直し)し、再構築後のcollect-keysに同じフォルダを `--rebuild-state` で渡します。
6. 旧鍵はPC内で拒否確認に使い、サーバーには送りません。
7. 引継ぎ後はPCの一時記録から退避内容と旧鍵の場所を除き、鍵自体は保管します。

| 残るもの・失敗 | 対応 |
|---|---|
| 外部の登録物 | 期限内の同じ資格で再実行し、回収まで公開を停止 |
| 一時Pod | 強制終了後は次のhealthで回収、不存在確認まで記録を保持 |
| 資源の差異 | 元の保守停止を維持し、復旧記録を残して原因を直し[資源更新](#資源dimensionを更新する)を再開 |
| 資源や旧クラスタの退避 | 本人が `cleanup-resource --run` か<br>`cleanup-retired-backups --source-cluster` で承認 |
| 消さない記録 | 本番データ・元の退避・保管鍵・解体完了・公開前判定・変更・退避・復旧・回収の証拠 |

承認の代行やprune-backupsでの代用は禁止です。<br>
ログ・退避・Discord通知・提供元の監査履歴は消えたとみなしません。

### 公開前の判定と項目の変更

原本は `docs/confirmation-test.yml` で、項目と検査を同じPRで変更します。<br>
342項目で、PRが99、毎週が97、変更直後が79、コマンドが67です。

1. ユーザーは[時限公開](setup.md#時間を限った公開)中にW01-15、W01-12、W01-16の順で画面を見て、運用担当者に答えます。<br>
    W01-16は許可していない別のメールアドレスを使い、届いた番号は入力しません。
2. 終了2分前に操作を止め、公開を延長しません。<br>
    閉鎖後、同じLANのWi-Fiに接続したiPhoneでW01-17を確認します。
    - 4件の所要時間は約15分です。
3. 運用担当者だけがubuntu-101でユーザーの答えを1件ずつ記録します。<br>
    `./setup.sh confirmation-test --screen-result 番号 OK`
4. 手入力は画面4件に限り、合否は人が決めます。<br>
    AIの判断で記録しません。
    - 不合格なら`OK`を`NG`に替え、未実施なら入力しません。
    - メールアドレス、確認コード、画像、端末情報は保存しません。
5. 運用担当者が未確認の全番号と理由をユーザーに示します。
6. 記録後は運用担当者が次の完了照合をやり直します。<br>
    承認された番号だけ1件ずつ指定し、未確認なしなら `--allow-unconfirmed` を省きます。

```bash
./setup.sh confirmation-test --finalize --allow-unconfirmed 項目番号 --output test-final.json
```

NG・番号過不足・時期違い・資材変更・片付け未完了なら公開できません。<br>
時限公開の許可、承認済みの未確認、別の版での成功は合格にしません。

| 項目 | 判断の注意 |
|---|---|
| S02-12 | 公開4件（音楽なしは3件）・管理10件、確認用Cookieと9002番への直接接続を確認 |
| W01-13 | 公開画面と情報の応答を確認できた場合だけ制限先の無応答を拒否とする |
| W01-18 | 専用環境で保存・画像差替2回・再作成後の保持と認証拒否を確認、本番SecretとPVCは使わず回収 |
| 対象外 | Cloudflareの別アプリが発行した有効な署名での確認 |
| W01-14 | 今回の認証済み全量世代を `TEST_RUN` に指定。<br>`./setup.sh restore-verify --run "$TEST_RUN"` の完了時に判定。<br>復元を繰り返さず、設定と画像の保存有無はローカル結果で確認 |
| B05-01・02、O12-03 | 同じUIDの全量退避からの復元だけを使い、通常日次、ゲーム単独、旧UIDの復元と区別 |
| O01-01 | 変更直後は期限の実効値を確認し、古い警告の解消は次の点検で確認 |

#### Minecraftの隔離確認試験

作り直し前と週次はubuntu-101がpve-01にあり、H01-03の3台が一致しCeph正常のときだけ行います。

| 条件 | 基準 |
|---|---|
| 未使用のVMID 904 | 8 vCPU・26 GiB、自動起動・外部NICなし、Kubernetes不参加 |
| 空き | ubuntu-101に10 GiB、pve-01に24 GiB、RBDに120 GiB |
| 物理メモリ | ubuntu-101・904・Ceph等の48 GiBが90%以内、空き27 GiB＋総量の10%以上 |
| 904内 | 8役で21 GiB以下、OS等2.4 GiB以下、空き2.6 GiB以上 |
| 10秒ごとの監視 | API 2秒・ゲーム1秒・OSD 100ミリ秒超が同じ項目で3回連続、監視不能2回連続で中断 |
| 即時中断 | Ceph異常・pve-01の空きメモリ10%未満・OOM終了 |
| ubuntu-101停止時 | pve-01の27分タイマーで所有確認した904だけを停止し、削除はubuntu-101で行う |

週次は目安35～78分で、開始53分以降は904を作りません。

- 確認先は `~/.local/state/linux-setup/game-trial-result.json` です。
- maximaは各機のCPU待ち（10秒平均）・メモリ使用率・遅延（ミリ秒）の最大値で、欠測は補いません。

1. 中断時は `game-trial-cleanup.json` とpve-01の所有印を照合し、番号だけで消しません。
2. ubuntu-101移動中やpve-01未接続なら記録を保持し、起動時の復旧かhealthで回収を再試行します。
3. タイマー解除と904・RBD・媒体の消去を確認し、回収記録を消します。
4. その後のH01-03不一致は確認試験の失敗で、回収はやり直しません。

| 隔離確認 | 確認すること |
|---|---|
| 回収待ち | 回収待ちでは隔離確認・更新・作り直し・解体・復元を止め、6時間・日次の退避とhealth・復旧を続けます。 |
| 制限時間 | 確認試験の制限は85分、ubuntu-101のlinux-confirmation.serviceの制限は95分です。 |
| 中断時 | 中断後の回収は8分まで、残り2分で通知・終了し、未完了なら所有記録を残します。 |
| 競合時 | 他処理との競合時は週次確認を即時見送り、定期退避・月次復元・更新は最長6時間待ちます。 |

#### 画面の確認と記録の再利用

- 毎週はW01-09・10・13・18、Minecraft停止・再開時はW01-11、全量復元後はW01-14です。
- 確認用に保護対象を止めず、通信待ちの超過は未確認とし公開を延長しません。
- 項目書・処理の変更後は旧完了記録を使わず、main更新時はPR検査も合わせ直します。
- 新番号や記録なしの画面4件は未実施で、CSVの日時・版は空欄にします。
- CSV登録失敗時は最新記録を残し、次の定期実行か変更後に再登録します。
- 破損記録は所有者限定で1世代退避して通知し、不明な結果を未実施に戻します。

保存先・負荷と診断は[補助説明](../platforms/setup/tools/confirmation-test.md)で確認します。

## 不備を見つけた場合

処理や手順に不備があれば、その処理を止めます。

1. 対象と秘密を除いた失敗内容を記録します。
2. 資材か手順を修正し、全検査とレビュー後に登録します。
3. `./setup.sh sync-repository` で同期し、完了案内の絶対パスから影響する処理を再実行します。
4. CSVで再確認した番号と結果を見て、旧版の成功を流用しません。

## Homepageの表示と設定

[保護先IPの変更](#保護先のipを変更する)と物理機自体の移行は分けます。<br>
物理機を移行する場合は別の移行計画で`nodes.proxmox`と管理用DNS・通信規則を確認します。

### 表示を変える

初期画面のカードは29件で、音楽共有を使わない場合は音楽カードだけ開けません。<br>
保存済みのリンクは変わりません。

1. ログイン不要の本体で右上の歯車を選び、別の公開名の設定画面を開きます。
2. Cloudflare Accessで許可メールを確認し、設定用パスワードを入力します。
3. 表題、リンクの名前・URL・分類・順番・表示、天気・時計・背景・ニュース・自動更新を選びます。
4. 天気は地域を検索して選び、時計のタイムゾーンは別に指定します。
5. 「文字の書体」とPC・スマートフォン別の表示位置を選び、「見本を表示」で確認して「保存」します。

- LANのIPから設定画面は直接開けません。
- 公開される初期リンクや公開名に認証や秘密のqueryを含めません。<br>
  リンクを変更してもCloudflareの公開経路は変わりません。

| 操作 | 結果 |
|---|---|
| 保存 | 次の自動更新で全端末に反映、初期値との差は画面下部で確認 |
| 取り消す | 未保存の変更を破棄 |
| 1つ前に戻す | 直近10回以内の履歴へ戻す |
| 初期値に戻す | Gitの初期値に戻す |
| 文字の書体 | すっきり（既定）、丸くやわらか、ゲーム風、和風・幻想的、ドット文字、端末の標準 |

| 表示の更新 | 確認すること |
|---|---|
| 画面の設定 | 画面の更新間隔は初期値30分で、0分なら自動更新を止めます。 |
| 更新の一時停止 | 入力・変換中、非表示、通信断の間は待ち、復帰後に1回更新します。 |
| 情報の取得 | 天気・ニュースは30分、リンク状態は約5分ごとに更新します。 |

- 緑は応答あり、赤は停止・エラー、灰色は確認中か対象外です。
- 外部403・429は緑、404・410・5xxは再試行後も続けば赤です。
- 自サービスは内部とconnectorを調べ、画面で変えたURLは公開HTTPSだけを確認します。

### 背景を選ぶ

選んだ画像は誰でも閲覧でき、登録済みの2枚は削除できません。

| 背景 | 初期の暗さ | 注意 |
|---|---|---|
| 天の川の湖 | 20% | 枠の濃さ指定は対象外 |
| 光る剣と炎の戦場 | 25% | 最低20%、PCは右寄り、スマートフォンは中央を推奨 |
| アップロードした画像 | 40% | 最新1枚だけで、使用中に削除すると初期背景に戻る |

1. 20MB以下のJPEG・PNG・WebPを選び、HEICを変換できなければJPEGで書き出します。
2. ブラウザーが付加情報を除き長辺2560px以内のWebPに変換し、サーバーが2MB以下か確認します。
3. 背景の切替で位置が推奨値に戻るため、端末別の位置と暗さを選び直し、見本で確認して保存します。

差替成功で旧画像は消え、失敗時は現在の画像が残ります。<br>
設定履歴に画像は含まれず、過去の設定でも現在の1枚を使います。

枠の濃さは `custom.css` の次の値を変えます。

- 炎は `--homepage-flame-panel-alpha`
- アップロードは `--homepage-upload-panel-alpha`

### 保存とパスワード

設定・履歴・画像・ログイン状態は `homepage/homepage-settings` PVCに残ります。

- 同期・Pod再作成では消えず、PVC退避・復元・解体の対象です。
- 設定が未作成なら初期値から保存できます。<br>
  読取り失敗・破損時は設定画面に理由を示し、表示を続けても書込みは止まります。

1. 保存先の接続と権限を確認し、設定・履歴・画像を保全します。
2. 破損時は[正常な退避から復元](#本番アプリのデータを戻す)し、設定画面を開き直します。
3. 警告が消え、設定と履歴を確認できてから保存します。

**Gitの初期値を変える場合**

1. Cloudflareが使えないときは管理PCで次の初期値を直します。<br>
    `platforms/kubernetes/apps/homepage/settings/homepage.yml`
2. アプリ専用入力は親直下を避け、各アプリのsettingsフォルダへ置きます。
3. Linuxフォルダで実行し、生成資材も同じPRに含めます。

```bash
python3 platforms/setup/maintenance/homepage_settings.py
```

4. 原本との一致を確認し、取込み後は[資材の同期と更新](#資材と固定版を更新する)で対象commitを反映します。
5. 保存済み設定が優先されるため、Access復帰後に「初期値に戻す」でGitの値を選びます。
6. Cloudflare経路・Access変更時は公開を閉じ、appsで準備し、練習と確認試験後にpublishします。

内容露出・転送先異常・記録不一致・本人確認を経ない応答（接続先の5xxを含む）は、通知失敗でも直ちに閉じます。<br>
通信断とCloudflareの診断ヘッダー付き5xxは10秒間隔で3回確認し、継続時は閉じずに通知します。

1. ubuntu-101の `settings_secret.yml` で次の値だけを変更します。<br>
    `applications.homepage.settings_password`
2. [通常の設定変更](#通常の設定を変更する)で `./setup.sh apply-settings` を実行し、全ログインの無効化を確認します。

- 仮の値や使い回しを避け、16文字以上の専用値にします。
- 無操作30分・最長12時間で切れ、連続5回の失敗で待ち時間が延び、再起動後も回数は残ります。
- Podには平文を渡さず、salt付きscryptハッシュと署名鍵を使います。
- 期限管理は任意で `security.credential_expiry.homepage_settings` を使います。
### 背景・ロゴと取得元

| 素材 | 確認すること |
|---|---|
| 星空 | 自作 |
| 人物 | 人物の背景は[CC0画像集](https://huggingface.co/datasets/alfredplpl/anime-with-caption-cc0)の行628を加工したものです。 |
| ロゴ | ロゴの配布条件は[ICONS-LICENSE.txt](../platforms/kubernetes/apps/homepage/site/images/icons/ICONS-LICENSE.txt)に収めています。<br>商標は各所有者に帰属します。 |
| 汎用SVG | Buffalo・PaperMC・BlueMap・ニコニコ動画・DistroWatchは自作の汎用SVGです。 |
| 書体 | 書体はサイト内から配信し、読込前や未対応の文字は端末の標準書体で表示します。 |

1. 書体の配布元と照合値は次のファイルで確認します。<br>
    `platforms/kubernetes/apps/homepage/site/fonts/fonts.json`
2. 同じフォルダの `*-OFL.txt` でSIL OFL 1.1を確認します。

- 配信元は両方・4Gamerだけ・gihyo.jpだけから選びます。
- [4Gamer](https://www.4gamer.net/rss/rss.shtml)は3件、[gihyo.jp](https://gihyo.jp/feed)は2件で、欠けた分はもう一方で補います。
- 見出し・日付・リンクを表示し、画像は4GamerのRSS分だけを使います。
- 天気はOpen-Meteo、祝日は固定データで、取得失敗時は前回値か未取得を表示します。

| 配布物 | 確認すること |
|---|---|
| 上限 | 配布定義は6ファイルで計9MBまでとし、旧ファイルを残しません。 |
| 表示と環境設定 | 表示と環境設定は `homepage-configuration.yml` にあります。 |
| 書体 | 書体は `homepage-fonts.yml` で管理し、表示やロゴだけの変更では書き換えません。 |
| 生成時 | 生成時は表示の固定値と任意機能の復帰用資材も更新し、コンテナ・Actionsの版は変えません。 |
| 版台帳からの同期 | Minecraftのjarと次のRookの固定版は版台帳から同期します。<br>`platforms/kubernetes/apps/rook-ceph/rook-scripts.lock.json` |

同期後はrepo-serverのメモリ使用量・OOMKilledの有無・同期時間を確認します。

W01-06〜08で自動更新・設定と画像の保存を確認し、Access中断・復帰と生成物の一致も確認します。<br>
許可外のメールは3分後に受信箱と迷惑メールを確認し、届いていれば番号を入力せず不合格とします。
