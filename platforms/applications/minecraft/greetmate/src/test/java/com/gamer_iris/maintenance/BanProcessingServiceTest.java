/*
######################################################################################################################################################
# ファイル   : BanProcessingServiceTest.java
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
package com.gamer_iris.maintenance;

import com.gamer_iris.cache.UserGreetingCacheManager;
import com.gamer_iris.config.ConfigManager;
import com.gamer_iris.maintenance.MaintenanceScheduler.OnlinePlayerSnapshot;
import com.gamer_iris.model.BanPlayerData;
import com.gamer_iris.model.PlayerData;
import com.gamer_iris.model.RoleData;
import com.gamer_iris.repository.BanPlayerDao;
import com.gamer_iris.repository.PlayerRoleDao;
import com.gamer_iris.repository.DataAccessException;
import org.junit.jupiter.api.Test;
import java.util.Date;
import java.util.UUID;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

/**
 * BanProcessingServiceの動作を確認するテストクラス
 */
class BanProcessingServiceTest {

    private final UUID senderUuid = UUID.randomUUID();
    private final UUID targetUuid = UUID.randomUUID();

    /**
     * 登録済みプレイヤーのBANが完了しロール別通知を生成することを確認
     */
    @Test
    void registerExistingTargetCompletesAndBroadcastMessageIsRoleBased() {
        PlayerData sender = player(senderUuid, 3);
        PlayerData target = player(targetUuid, 2);
        RoleData role = role(2, "role2 %s");
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid)).thenReturn(sender);
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(target);
            players.when(() -> PlayerRoleDao.findRoleByRoleId(2)).thenReturn(role);
            players.when(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid)).thenReturn(true);
            bans.when(() -> BanPlayerDao.insert(any())).thenReturn(true);

            var result = BanProcessingService.register(request());
            assertEquals(BanProcessingService.Status.COMPLETED, result.status());
            assertEquals("role2 Target", result.notification().message());
            cache.verify(() -> UserGreetingCacheManager.remove(targetUuid));
        }
    }

    /**
     * 未登録プレイヤーを削除せずBAN登録が完了することを確認
     */
    @Test
    void registerMissingTargetCompletesWithoutDelete() {
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid)).thenReturn(player(senderUuid, 4));
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(null);
            players.when(() -> PlayerRoleDao.findRoleByRoleId(0)).thenReturn(role(0, "default-role %s"));
            bans.when(() -> BanPlayerDao.insert(any())).thenReturn(true);
            var result = BanProcessingService.register(request());
            assertEquals(BanProcessingService.Status.COMPLETED, result.status());
            assertEquals("default-role Target", result.notification().message());
            players.verify(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid), never());
            cache.verify(() -> UserGreetingCacheManager.remove(targetUuid));
        }
    }

    /**
     * BAN登録失敗時に削除とキャッシュ操作を行わないことを確認
     */
    @Test
    void insertFailureHasNoDeleteOrCacheSideEffect() {
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid)).thenReturn(player(senderUuid, 3));
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(player(targetUuid, 1));
            bans.when(() -> BanPlayerDao.insert(any())).thenReturn(false);
            assertEquals(BanProcessingService.Status.INSERT_FAILED,
                BanProcessingService.register(request()).status());
            players.verify(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid), never());
            cache.verifyNoInteractions();
        }
    }

    /**
     * プレイヤー削除失敗時に保留となりメンテナンスで再試行することを確認
     */
    @Test
    void deleteFailureRemainsPendingForMaintenanceRetry() {
        BanPlayerData ban = ban(1);
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid)).thenReturn(player(senderUuid, 3));
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(player(targetUuid, 1));
            players.when(() -> PlayerRoleDao.findRoleByRoleId(1)).thenReturn(role(1, "role1 %s"));
            players.when(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid)).thenReturn(false, true);
            bans.when(() -> BanPlayerDao.insert(any())).thenReturn(true);
            assertEquals(BanProcessingService.Status.PENDING, BanProcessingService.register(request()).status());
            cache.verifyNoInteractions();
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban));
            bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid)).thenReturn(true);
            var maintenance = BanProcessingService.performMaintenance(java.util.List.of());
            assertEquals("role1 Target", maintenance.notifications().getFirst().message());
            cache.verify(() -> UserGreetingCacheManager.remove(targetUuid));
        }
    }

    /**
     * プレイヤー情報がない既存BANを処理済みとして扱うことを確認
     */
    @Test
    void existingBanWithoutPlayerIsAlreadyConsumed() {
        try (var players = mockStatic(PlayerRoleDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class);
            var config = mockStatic(ConfigManager.class)) {
            players.when(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid)).thenReturn(false);
            config.when(ConfigManager::getDefaultBanMessage).thenReturn("default %s");
            try (var bans = mockStatic(BanPlayerDao.class)) {
                bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(0)));
                bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid)).thenReturn(true);
                assertTrue(BanProcessingService.performMaintenance(java.util.List.of()).notifications().isEmpty());
            }
            cache.verifyNoInteractions();
        }
    }

    /**
     * 各ロールとフォールバックからBAN通知を解決できることを確認
     */
    @Test
    void maintenanceExistingBanResolvesRolesZeroThroughFourAndFallbacks() {
        try (var players = mockStatic(PlayerRoleDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class);
            var config = mockStatic(ConfigManager.class)) {
            players.when(() -> PlayerRoleDao.deletePlayerByUUID(any())).thenReturn(true);
            config.when(ConfigManager::getDefaultBanMessage).thenReturn("default %s");
            try (var bans = mockStatic(BanPlayerDao.class)) {
                bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid)).thenReturn(true);
                for (int roleId = 0; roleId <= 4; roleId++) {
                    int currentRole = roleId;
                    players.when(() -> PlayerRoleDao.findRoleByRoleId(currentRole))
                        .thenReturn(role(roleId, "role" + roleId + " %s"));
                    BanPlayerData current = ban(roleId);
                    bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(current));
                    assertEquals("role" + roleId + " Target",
                        BanProcessingService.performMaintenance(java.util.List.of()).notifications().getFirst()
                            .message());
                }
                players.when(() -> PlayerRoleDao.findRoleByRoleId(97)).thenReturn(role(97, null));
                players.when(() -> PlayerRoleDao.findRoleByRoleId(98)).thenReturn(null);
                players.when(() -> PlayerRoleDao.findRoleByRoleId(99)).thenReturn(role(99, " "));
                for (int roleId : new int[] { 97, 98, 99 }) {
                    bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(roleId)));
                    assertEquals("default Target", BanProcessingService.performMaintenance(java.util.List.of())
                        .notifications().getFirst().message());
                }
                cache.verify(() -> UserGreetingCacheManager.remove(targetUuid), times(8));
            }
        }
    }

    /**
     * 権限のない実行者がBAN登録できないことを確認
     */
    @Test
    void unauthorizedSenderDoesNotInsert() {
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid)).thenReturn(player(senderUuid, 2));
            assertEquals(BanProcessingService.Status.NOT_AUTHORIZED,
                BanProcessingService.register(request()).status());
            bans.verifyNoInteractions();
        }
    }

    /**
     * 無効なBAN情報を除外しオンラインプレイヤーの活動日時を更新することを確認
     */
    @Test
    void staleBanIsSkippedAndExistingOnlinePlayerIsTouched() {
        var online = new OnlinePlayerSnapshot(targetUuid, "Current");
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class);
            var logs = mockStatic(
                com.gamer_iris.logging.LogWriter.class)) {
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(1)));
            bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid)).thenReturn(false);
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(player(targetUuid, 3));
            players.when(() -> PlayerRoleDao.touchPlayerActivityOrThrow(targetUuid, "Current")).thenReturn(true);
            cache.when(() -> UserGreetingCacheManager.contains(targetUuid)).thenReturn(true);
            var result = BanProcessingService.performMaintenance(java.util.List.<OnlinePlayerSnapshot>of(online));
            assertTrue(result.notifications().isEmpty());
            players.verify(() -> PlayerRoleDao.touchPlayerActivityOrThrow(targetUuid, "Current"));
            logs.verify(() -> com.gamer_iris.logging.LogWriter.writeInfo(contains("activity")));
        }
    }

    /**
     * 登録失敗を記録せず古い通知を拒否することを確認
     */
    @Test
    void failedAtomicInsertIsNotLoggedAndStaleNotificationIsRejected() {
        var online = new OnlinePlayerSnapshot(targetUuid, "Missing");
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class);
            var logs = mockStatic(
                com.gamer_iris.logging.LogWriter.class)) {
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of());
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(null);
            players.when(() -> PlayerRoleDao.insertPlayerOrThrow(targetUuid, "Missing", 0)).thenReturn(false);
            cache.when(() -> UserGreetingCacheManager.contains(targetUuid)).thenReturn(true);
            BanProcessingService.performMaintenance(java.util.List.<OnlinePlayerSnapshot>of(online));
            logs.verify(() -> com.gamer_iris.logging.LogWriter.writeInfo(contains("新規登録")), never());
            assertFalse(BanProcessingService.consumeIfCurrent(
                new BanProcessingService.PreparedNotification(targetUuid, Long.MIN_VALUE, "stale")));
        }
    }

    /**
     * BANコマンドとメンテナンスの競合時に通知が一度だけ生成されることを確認
     *
     * @throws Exception 非同期処理の待機に失敗した場合
     */
    @Test
    void commandAndMaintenanceCompetitionProducesOneBroadcastMessage() throws Exception {
        var playerRowPresent = new java.util.concurrent.atomic.AtomicBoolean(true);
        var start = new java.util.concurrent.CountDownLatch(1);
        var executor = java.util.concurrent.Executors.newFixedThreadPool(2);
        try {
            var command = executor.submit(() -> {
                try (var players = mockStatic(PlayerRoleDao.class);
                    var bans = mockStatic(BanPlayerDao.class);
                    var _ = mockStatic(UserGreetingCacheManager.class)) {
                    players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid))
                        .thenReturn(player(senderUuid, 3));
                    players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid))
                        .thenReturn(player(targetUuid, 1));
                    players.when(() -> PlayerRoleDao.findRoleByRoleId(1)).thenReturn(role(1, "role1 %s"));
                    players.when(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid))
                        .thenAnswer(_ -> playerRowPresent.compareAndSet(true, false));
                    bans.when(() -> BanPlayerDao.insert(any())).thenReturn(true);
                    assertTrue(start.await(10, java.util.concurrent.TimeUnit.SECONDS));
                    var notification = BanProcessingService.register(request()).notification();
                    return notification == null ? null : notification.message();
                }
            });
            var maintenance = executor.submit(() -> {
                try (var players = mockStatic(PlayerRoleDao.class);
                    var bans = mockStatic(BanPlayerDao.class);
                    var _ = mockStatic(UserGreetingCacheManager.class)) {
                    players.when(() -> PlayerRoleDao.findRoleByRoleId(1)).thenReturn(role(1, "role1 %s"));
                    players.when(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid))
                        .thenAnswer(_ -> playerRowPresent.compareAndSet(true, false));
                    bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(1)));
                    bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid)).thenReturn(true);
                    assertTrue(start.await(10, java.util.concurrent.TimeUnit.SECONDS));
                    var result = BanProcessingService.performMaintenance(java.util.List.of());
                    return result.notifications().isEmpty() ? null : result.notifications().getFirst().message();
                }
            });
            start.countDown();
            long messages = java.util.stream.Stream.of(
                command.get(10, java.util.concurrent.TimeUnit.SECONDS),
                maintenance.get(10, java.util.concurrent.TimeUnit.SECONDS))
                .filter(java.util.Objects::nonNull)
                .count();
            assertEquals(1L, messages);
        } finally {
            executor.shutdown();
            assertTrue(executor.awaitTermination(10, java.util.concurrent.TimeUnit.SECONDS));
        }
    }

    /**
     * 対象検索のDB障害でBAN登録を中止することを確認
     */
    @Test
    void targetLookupDatabaseErrorStopsBanRegistration() {
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid)).thenReturn(player(senderUuid, 3));
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid))
                .thenThrow(new DataAccessException("target", new java.sql.SQLException("target")));
            var result = BanProcessingService.register(request());
            assertEquals(BanProcessingService.Status.INTERNAL_ERROR, result.status());
            bans.verify(() -> BanPlayerDao.insert(any()), never());
            players.verify(() -> PlayerRoleDao.deletePlayerByUUID(any()), never());
            cache.verifyNoInteractions();
        }
    }

    /**
     * BAN解除時のDB障害を内部エラーとして返すことを確認
     */
    @Test
    void unbanDeleteDatabaseErrorIsInternalError() {
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid)).thenReturn(player(senderUuid, 3));
            bans.when(() -> BanPlayerDao.deleteOrThrow(targetUuid))
                .thenThrow(new DataAccessException("delete", new java.sql.SQLException("delete")));
            assertEquals(BanProcessingService.UnbanResult.INTERNAL_ERROR,
                BanProcessingService.unban(new BanProcessingService.UnbanRequest(senderUuid, targetUuid)));
        }
    }

    /**
     * BAN一覧取得のDB障害でオンライン同期を中止することを確認
     */
    @Test
    void getAllDatabaseErrorStopsOnlineSynchronization() {
        var online = new OnlinePlayerSnapshot(targetUuid, "Online");
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            bans.when(BanPlayerDao::getAllOrThrow)
                .thenThrow(new DataAccessException("all", new java.sql.SQLException("all")));
            assertTrue(BanProcessingService.performMaintenance(java.util.List.<OnlinePlayerSnapshot>of(online)).notifications().isEmpty());
            players.verifyNoInteractions();
            cache.verifyNoInteractions();
        }
    }

    /**
     * BAN存在確認のDB障害でオンライン同期を中止することを確認
     */
    @Test
    void existsDatabaseErrorStopsOnlineSynchronization() {
        var online = new OnlinePlayerSnapshot(targetUuid, "Online");
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(1)));
            bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid))
                .thenThrow(new DataAccessException("exists", new java.sql.SQLException("exists")));
            assertTrue(BanProcessingService.performMaintenance(java.util.List.<OnlinePlayerSnapshot>of(online)).notifications().isEmpty());
            players.verifyNoInteractions();
            cache.verifyNoInteractions();
        }
    }

    /**
     * プレイヤー登録のDB障害後にキャッシュ構築を行わないことを確認
     */
    @Test
    void onlineInsertDatabaseErrorDoesNotBuildCacheOrContinueSynchronization() {
        var snapshot = new OnlinePlayerSnapshot(targetUuid, "Missing");
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of());
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(null);
            players.when(() -> PlayerRoleDao.insertPlayerOrThrow(targetUuid, "Missing", 0))
                .thenThrow(new DataAccessException("insert failed", new java.sql.SQLException()));

            assertTrue(BanProcessingService.performMaintenance(java.util.List.<OnlinePlayerSnapshot>of(snapshot)).notifications().isEmpty());
            cache.verifyNoInteractions();
            players.verify(() -> PlayerRoleDao.touchPlayerActivityOrThrow(any(), anyString()), never());
        }
    }

    /**
     * 活動日時更新のDB障害後にキャッシュ構築を行わないことを確認
     */
    @Test
    void onlineTouchDatabaseErrorDoesNotBuildCacheOrContinueSynchronization() {
        var snapshot = new OnlinePlayerSnapshot(targetUuid, "Current");
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of());
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(player(targetUuid, 3));
            players.when(() -> PlayerRoleDao.touchPlayerActivityOrThrow(targetUuid, "Current"))
                .thenThrow(new DataAccessException("touch failed", new java.sql.SQLException()));

            assertTrue(BanProcessingService.performMaintenance(java.util.List.<OnlinePlayerSnapshot>of(snapshot)).notifications().isEmpty());
            cache.verifyNoInteractions();
            players.verify(() -> PlayerRoleDao.insertPlayerOrThrow(any(), anyString(), anyInt()), never());
        }
    }

    /**
     * 後続BANのDB障害発生時も準備済み通知が保持されることを確認
     */
    @Test
    void completedBanNotificationSurvivesLaterBanExistsDatabaseError() {
        UUID secondUuid = UUID.randomUUID();
        BanPlayerData secondBan = new BanPlayerData(2, "Second", 2, secondUuid, "reason", new Date());
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var _ = mockStatic(UserGreetingCacheManager.class)) {
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(1), secondBan));
            bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid)).thenReturn(true);
            bans.when(() -> BanPlayerDao.existsOrThrow(secondUuid))
                .thenThrow(new DataAccessException("exists failed", new java.sql.SQLException()));
            players.when(() -> PlayerRoleDao.findRoleByRoleId(1)).thenReturn(role(1, "role1 %s"));
            players.when(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid)).thenReturn(true, false);

            var first = BanProcessingService.performMaintenance(java.util.List.of());
            assertEquals(1, first.notifications().size());
            assertTrue(BanProcessingService.consumeIfCurrent(first.notifications().getFirst()));

            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(1)));
            var next = BanProcessingService.performMaintenance(java.util.List.of());
            assertTrue(next.notifications().isEmpty());
        }
    }

    /**
     * 後続オンライン同期のDB障害発生時も準備済み通知が保持されることを確認
     */
    @Test
    void completedBanNotificationSurvivesLaterOnlineTouchDatabaseError() {
        UUID onlineUuid = UUID.randomUUID();
        var online = new OnlinePlayerSnapshot(onlineUuid, "Online");
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var _ = mockStatic(UserGreetingCacheManager.class)) {
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(1)));
            bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid)).thenReturn(true);
            players.when(() -> PlayerRoleDao.findRoleByRoleId(1)).thenReturn(role(1, "role1 %s"));
            players.when(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid)).thenReturn(true);
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(onlineUuid)).thenReturn(player(onlineUuid, 3));
            players.when(() -> PlayerRoleDao.touchPlayerActivityOrThrow(onlineUuid, "Online"))
                .thenThrow(new DataAccessException("touch failed", new java.sql.SQLException()));

            var result = BanProcessingService.performMaintenance(java.util.List.<OnlinePlayerSnapshot>of(online));
            assertEquals(1, result.notifications().size());
            assertTrue(BanProcessingService.consumeIfCurrent(result.notifications().getFirst()));
        }
    }

    /**
     * BAN解除によって準備済み通知が無効化されることを確認
     */
    @Test
    void maintenancePreparedNotificationIsCancelledByActualUnban() {
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var _ = mockStatic(UserGreetingCacheManager.class)) {
            players.when(() -> PlayerRoleDao.findRoleByRoleId(1)).thenReturn(role(1, "role1 %s"));
            players.when(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid)).thenReturn(true);
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid)).thenReturn(player(senderUuid, 3));
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(1)));
            bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid)).thenReturn(true);
            bans.when(() -> BanPlayerDao.deleteOrThrow(targetUuid)).thenReturn(true);
            var notification = BanProcessingService.performMaintenance(java.util.List.of())
                .notifications().getFirst();
            assertEquals(BanProcessingService.UnbanResult.COMPLETED,
                BanProcessingService.unban(new BanProcessingService.UnbanRequest(senderUuid, targetUuid)));
            assertFalse(BanProcessingService.consumeIfCurrent(notification));
        }
    }

    /**
     * BAN解除後の古い一覧情報を無害なデータとして扱うことを確認
     */
    @Test
    void actualUnbanBeforeMaintenanceMakesStaleGetAllEntryHarmless() {
        try (var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(senderUuid)).thenReturn(player(senderUuid, 3));
            bans.when(() -> BanPlayerDao.deleteOrThrow(targetUuid)).thenReturn(true);
            assertEquals(BanProcessingService.UnbanResult.COMPLETED,
                BanProcessingService.unban(new BanProcessingService.UnbanRequest(senderUuid, targetUuid)));

            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(java.util.List.of(ban(1)));
            bans.when(() -> BanPlayerDao.existsOrThrow(targetUuid)).thenReturn(false);
            var result = BanProcessingService.performMaintenance(java.util.List.of());
            assertTrue(result.notifications().isEmpty());
            players.verify(() -> PlayerRoleDao.deletePlayerByUUID(targetUuid), never());
            cache.verifyNoInteractions();
        }
    }

    /**
     * BAN登録要求を生成
     *
     * @return BAN登録要求
     */
    private BanProcessingService.CommandRequest request() {
        return new BanProcessingService.CommandRequest(senderUuid, targetUuid, "Target", "reason");
    }

    /**
     * テスト用BANプレイヤー情報を生成
     *
     * @param role ロールID
     * @return BANプレイヤー情報
     */
    private BanPlayerData ban(int role) {
        return new BanPlayerData(1, "Target", role, targetUuid, "reason", new Date());
    }

    /**
     * テスト用プレイヤー情報を生成
     *
     * @param uuid プレイヤーUUID
     * @param role ロールID
     * @return プレイヤー情報
     */
    private PlayerData player(UUID uuid, int role) {
        return new PlayerData(1, "player", role, uuid, new Date());
    }

    /**
     * テスト用ロール情報を生成
     *
     * @param role    ロールID
     * @param banText BANメッセージ
     * @return ロール情報
     */
    private RoleData role(int role, String banText) {
        return new RoleData(1, role, "role", "in", "out", "kick", banText, new Date());
    }
}
