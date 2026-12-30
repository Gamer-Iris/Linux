/*
######################################################################################################################################################
# ファイル   : BanProcessingService.java
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
package com.gamer_iris.maintenance;

import com.gamer_iris.cache.UserGreetingCacheManager;
import com.gamer_iris.model.BanPlayerData;
import com.gamer_iris.model.PlayerData;
import com.gamer_iris.notification.NotificationDispatcher;
import com.gamer_iris.repository.BanPlayerDao;
import com.gamer_iris.repository.PlayerRoleDao;
import com.gamer_iris.repository.DataAccessException;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.locks.ReentrantLock;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Bukkit APIに依存しないBAN関連DB処理を提供するサービスクラス
 */
public final class BanProcessingService {
    private static final ReentrantLock BAN_PROCESSING_LOCK = new ReentrantLock();
    private static final Map<UUID, Long> activeNotificationTokens = new ConcurrentHashMap<>();
    private static final AtomicLong notificationSequence = new AtomicLong();

    /**
     * インスタンス化を禁止
     */
    private BanProcessingService() {
    }

    /**
     * BAN情報を登録して通知を準備
     *
     * @param request BAN登録要求
     * @return BAN登録結果
     */
    public static CommandResult register(CommandRequest request) {
        BAN_PROCESSING_LOCK.lock();
        try {
            PlayerData sender = PlayerRoleDao.findPlayerByUUIDOrThrow(request.senderUuid());
            if (!isAdministrator(sender)) {
                return new CommandResult(Status.NOT_AUTHORIZED, null);
            }
            PlayerData target = PlayerRoleDao.findPlayerByUUIDOrThrow(request.targetUuid());
            int role = target == null ? 0 : target.getRole();
            BanPlayerData ban = new BanPlayerData(0, request.targetName(), role, request.targetUuid(),
                request.reason(), new Date());
            if (!BanPlayerDao.insert(ban)) {
                return new CommandResult(Status.INSERT_FAILED, null);
            }
            String message = NotificationDispatcher.resolveBanMessage(ban);
            if (target != null && !PlayerRoleDao.deletePlayerByUUID(request.targetUuid())) {
                return new CommandResult(Status.PENDING, null);
            }
            UserGreetingCacheManager.remove(request.targetUuid());
            return new CommandResult(Status.COMPLETED, prepareNotification(request.targetUuid(), message));
        } catch (DataAccessException e) {
            return new CommandResult(Status.INTERNAL_ERROR, null);
        } finally {
            BAN_PROCESSING_LOCK.unlock();
        }
    }

    /**
     * BAN情報を削除
     *
     * @param request BAN解除要求
     * @return BAN解除結果
     */
    public static UnbanResult unban(UnbanRequest request) {
        BAN_PROCESSING_LOCK.lock();
        try {
            if (!isAdministrator(PlayerRoleDao.findPlayerByUUIDOrThrow(request.senderUuid()))) {
                return UnbanResult.NOT_AUTHORIZED;
            }
            if (!BanPlayerDao.deleteOrThrow(request.targetUuid())) {
                return UnbanResult.NOT_FOUND;
            }
            activeNotificationTokens.remove(request.targetUuid());
            return UnbanResult.COMPLETED;
        } catch (DataAccessException e) {
            return UnbanResult.INTERNAL_ERROR;
        } finally {
            BAN_PROCESSING_LOCK.unlock();
        }
    }

    /**
     * BAN反映とオンラインプレイヤー情報の同期を実行
     *
     * @param players オンラインプレイヤー情報一覧
     * @return メンテナンス結果
     */
    static MaintenanceResult performMaintenance(List<MaintenanceScheduler.OnlinePlayerSnapshot> players) {
        Set<UUID> banned = new HashSet<>();
        List<PreparedNotification> notifications = new ArrayList<>();
        BAN_PROCESSING_LOCK.lock();
        try {
            List<BanPlayerData> bans = BanPlayerDao.getAllOrThrow();
            for (BanPlayerData ban : bans) {
                UUID uuid = ban.getUuid();
                if (!BanPlayerDao.existsOrThrow(uuid)) {
                    continue;
                }
                banned.add(uuid);
                String message = NotificationDispatcher.resolveBanMessage(ban);
                if (PlayerRoleDao.deletePlayerByUUID(uuid)) {
                    UserGreetingCacheManager.remove(uuid);
                    notifications.add(prepareNotification(uuid, message));
                }
            }
            for (MaintenanceScheduler.OnlinePlayerSnapshot player : players) {
                if (banned.contains(player.uuid())) {
                    continue;
                }
                PlayerData data = PlayerRoleDao.findPlayerByUUIDOrThrow(player.uuid());
                if (data == null) {
                    if (PlayerRoleDao.insertPlayerOrThrow(player.uuid(), player.name(), 0)) {
                        com.gamer_iris.logging.LogWriter.writeInfo("[Greetmate] " + player.name() + " をDBに新規登録しました。");
                    }
                } else if (PlayerRoleDao.touchPlayerActivityOrThrow(player.uuid(), player.name())) {
                    com.gamer_iris.logging.LogWriter.writeInfo("[Greetmate] " + player.name() + " のactivityを更新しました。");
                }
                if (!UserGreetingCacheManager.contains(player.uuid())) {
                    UserGreetingCacheManager.buildAndCache(player.uuid());
                    com.gamer_iris.logging.LogWriter.writeInfo("[Greetmate] " + player.name() + " のキャッシュ情報を投入しました。");
                }
            }
            return new MaintenanceResult(Set.copyOf(banned), List.copyOf(notifications));
        } catch (DataAccessException e) {
            return new MaintenanceResult(Set.copyOf(banned), List.copyOf(notifications));
        } finally {
            BAN_PROCESSING_LOCK.unlock();
        }
    }

    /**
     * 最終活動日時が閾値を超えたプレイヤー情報を削除
     *
     * @param thresholdDays 利用終了と判断する間隔日数
     * @return 削除件数
     */
    static int cleanup(int thresholdDays) {
        BAN_PROCESSING_LOCK.lock();
        try {
            return PlayerRoleDao.deleteInactivePlayers(thresholdDays);
        } finally {
            BAN_PROCESSING_LOCK.unlock();
        }
    }

    /**
     * 通知が最新であることを確認して使用済みに更新
     *
     * @param notification 確認対象通知
     * @return 最新の通知で使用済みに更新できた場合true
     */
    public static boolean consumeIfCurrent(PreparedNotification notification) {
        return activeNotificationTokens.remove(notification.uuid(), notification.token());
    }

    /**
     * 通知が最新である場合に破棄
     *
     * @param notification 破棄対象通知
     */
    public static void discardIfCurrent(PreparedNotification notification) {
        activeNotificationTokens.remove(notification.uuid(), notification.token());
    }

    /**
     * プレイヤーが管理者ロールか確認
     *
     * @param player プレイヤー情報
     * @return 管理者ロールの場合true
     */
    private static boolean isAdministrator(PlayerData player) {
        return player != null && (player.getRole() == 3 || player.getRole() == 4);
    }

    /**
     * 最新通知として識別できる通知情報を生成
     *
     * @param uuid    対象プレイヤーUUID
     * @param message 通知メッセージ
     * @return 準備済み通知
     */
    private static PreparedNotification prepareNotification(UUID uuid, String message) {
        long token = notificationSequence.incrementAndGet();
        activeNotificationTokens.put(uuid, token);
        return new PreparedNotification(uuid, token, message);
    }

    /**
     * BAN登録要求を保持
     *
     * @param senderUuid 実行者UUID
     * @param targetUuid 対象プレイヤーUUID
     * @param targetName 対象プレイヤー名
     * @param reason     BAN理由
     */
    public record CommandRequest(UUID senderUuid, UUID targetUuid, String targetName, String reason) {
    }

    /**
     * BAN登録結果を保持
     *
     * @param status       処理状態
     * @param notification 準備済み通知 通知がない場合はnull
     */
    public record CommandResult(Status status, PreparedNotification notification) {
    }

    /**
     * BAN解除要求を保持
     *
     * @param senderUuid 実行者UUID
     * @param targetUuid 対象プレイヤーUUID
     */
    public record UnbanRequest(UUID senderUuid, UUID targetUuid) {
    }

    /**
     * 送信前のBAN通知を保持
     *
     * @param uuid    対象プレイヤーUUID
     * @param token   通知識別子
     * @param message 通知メッセージ
     */
    public record PreparedNotification(UUID uuid, long token, String message) {
    }

    /**
     * 定期メンテナンス結果を保持
     *
     * @param bannedUuids   BAN対象UUID一覧
     * @param notifications 準備済み通知一覧
     */
    public record MaintenanceResult(Set<UUID> bannedUuids, List<PreparedNotification> notifications) {
    }

    /**
     * BAN登録処理の状態
     */
    public enum Status {
        COMPLETED, PENDING, INSERT_FAILED, NOT_AUTHORIZED, INTERNAL_ERROR
    }

    /**
     * BAN解除処理の結果
     */
    public enum UnbanResult {
        COMPLETED, NOT_FOUND, NOT_AUTHORIZED, INTERNAL_ERROR
    }
}
