/*
######################################################################################################################################################
# ファイル   : MaintenanceSchedulerTest.java
# 
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
# 
######################################################################################################################################################
*/
package com.gamer_iris.maintenance;

import com.gamer_iris.Main;
import com.gamer_iris.cache.UserGreetingCacheManager;
import com.gamer_iris.config.ConfigManager;
import com.gamer_iris.logging.LogWriter;
import com.gamer_iris.maintenance.MaintenanceScheduler.OnlinePlayerSnapshot;
import com.gamer_iris.model.BanPlayerData;
import com.gamer_iris.model.PlayerData;
import com.gamer_iris.model.RoleData;
import com.gamer_iris.notification.NotificationDispatcher;
import com.gamer_iris.repository.BanPlayerDao;
import com.gamer_iris.repository.PlayerRoleDao;
import org.bukkit.Bukkit;
import org.bukkit.Server;
import org.bukkit.entity.Player;
import org.bukkit.plugin.PluginManager;
import org.bukkit.scheduler.BukkitScheduler;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import java.util.List;
import java.util.UUID;
import java.util.Date;
import java.util.Set;
import static java.util.Objects.requireNonNull;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.contains;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.*;

/**
 * MaintenanceScheduler のユニットテストクラス
 */
class MaintenanceSchedulerTest {

    /**
     * コンストラクタのカバレッジ確認
     */
    @Test
    void testMaintenanceSchedulerConstructor_CoverageOnly() {
        new MaintenanceScheduler();
    }

    /**
     * スケジューラ起動時にタスクがスケジュールされる場合
     */
    @Test
    void testStart_ShouldScheduleTasks() {
        Main mainMock = mock(Main.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);

        try (
            var bukkitMock = mockStatic(Bukkit.class);
            var configMock = mockStatic(ConfigManager.class);
            var mainStaticMock = mockStatic(Main.class)) {
            mainStaticMock.when(Main::getInstance).thenReturn(mainMock);
            bukkitMock.when(Bukkit::getScheduler).thenReturn(scheduler);
            configMock.when(ConfigManager::getSyncIntervalSeconds).thenReturn(10);
            configMock.when(ConfigManager::getCleanupIntervalHours).thenReturn(1);

            MaintenanceScheduler.start();

            var syncTimerTask = ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskTimer(eq(mainMock), syncTimerTask.capture(), eq(0L), eq(200L));
            verify(scheduler).runTaskTimerAsynchronously(eq(mainMock), any(Runnable.class), eq(72000L), eq(72000L));

            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(List.of());
            requireNonNull(syncTimerTask.getValue()).run();

            var asyncTask = ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(eq(mainMock), asyncTask.capture());

            try (var banMock = mockStatic(BanPlayerDao.class);
                var _ = mockStatic(LogWriter.class)) {
                banMock.when(BanPlayerDao::getAllOrThrow).thenReturn(List.of());
                requireNonNull(asyncTask.getValue()).run();
            }
        }
    }

    /**
     * メンテナンス実行時にBAN対象プレイヤーを処理する場合
     */
    @Test
    void testPerformMaintenance_AndBanHandling() {
        Main plugin = mock(Main.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        UUID uuid = UUID.randomUUID();
        UUID administratorUuid = UUID.randomUUID();
        String name = "TestPlayer";

        BanPlayerData ban = new BanPlayerData(1, name, 0, uuid, "reason", null);
        RoleData role = new RoleData(1, 0, "role", "in", "out", "kick", "BAN %s", new Date());
        Player recipient = mock(Player.class);

        try (
            var bukkitMock = mockStatic(Bukkit.class);
            var roleDaoMock = mockStatic(PlayerRoleDao.class);
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var logMock = mockStatic(LogWriter.class);
            var banDaoMock = mockStatic(BanPlayerDao.class)) {
            bukkitMock.when(Bukkit::getScheduler).thenReturn(scheduler);
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(recipient));
            roleDaoMock.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(uuid)).thenReturn(null);
            roleDaoMock.when(() -> PlayerRoleDao.insertPlayerOrThrow(uuid, name, 0)).thenReturn(true);
            cacheMock.when(() -> UserGreetingCacheManager.contains(uuid)).thenReturn(false);
            banDaoMock.when(BanPlayerDao::getAllOrThrow).thenReturn(List.of(ban));
            banDaoMock.when(() -> BanPlayerDao.existsOrThrow(uuid)).thenReturn(true);
            roleDaoMock.when(() -> PlayerRoleDao.deletePlayerByUUID(uuid)).thenReturn(true);
            roleDaoMock.when(() -> PlayerRoleDao.findRoleByRoleId(0)).thenReturn(role);
            PlayerData administrator = mock(PlayerData.class);
            when(administrator.getRole()).thenReturn(3);
            roleDaoMock.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(administratorUuid))
                .thenReturn(administrator);
            banDaoMock.when(() -> BanPlayerDao.deleteOrThrow(uuid)).thenReturn(true);

            MaintenanceSchedulerTestable.runMaintenance(plugin,
                List.<OnlinePlayerSnapshot>of(new OnlinePlayerSnapshot(uuid, name)));

            logMock.verify(() -> LogWriter.writeInfo(contains("定期メンテナンス処理を開始")));
            roleDaoMock.verify(() -> PlayerRoleDao.insertPlayerOrThrow(uuid, name, 0), never());
            cacheMock.verify(() -> UserGreetingCacheManager.remove(uuid));
            var notification = ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTask(eq(plugin), notification.capture());
            requireNonNull(notification.getValue()).run();
            verify(recipient).sendMessage("BAN TestPlayer");

            MaintenanceSchedulerTestable.runMaintenance(plugin,
                List.<OnlinePlayerSnapshot>of(new OnlinePlayerSnapshot(uuid, name)));
            verify(scheduler, times(2)).runTask(eq(plugin), notification.capture());
            assertEquals(BanProcessingService.UnbanResult.COMPLETED,
                BanProcessingService.unban(new BanProcessingService.UnbanRequest(administratorUuid, uuid)));
            requireNonNull(notification.getAllValues().getLast()).run();
            verify(recipient, times(1)).sendMessage("BAN TestPlayer");
        }
    }

    /**
     * 同期通知の登録に失敗したら、準備済みの全トークンを無効にして後から送らないことの確認
     */
    @Test
    void testSyncTaskRegistrationFailureDiscardsAllPreparedNotificationTokens() {
        Main plugin = mock(Main.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        UUID firstUuid = UUID.randomUUID();
        UUID secondUuid = UUID.randomUUID();
        BanPlayerData first = new BanPlayerData(1, "First", 0, firstUuid, "reason", null);
        BanPlayerData second = new BanPlayerData(2, "Second", 0, secondUuid, "reason", null);
        RoleData role = new RoleData(1, 0, "role", "in", "out", "kick", "BAN %s", new Date());

        try (var bukkit = mockStatic(Bukkit.class);
            var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var _ = mockStatic(UserGreetingCacheManager.class);
            var logs = mockStatic(LogWriter.class)) {
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            when(scheduler.runTask(eq(plugin), any(Runnable.class))).thenThrow(new RuntimeException("schedule"));
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(List.of(first, second));
            bans.when(() -> BanPlayerDao.existsOrThrow(firstUuid)).thenReturn(true);
            bans.when(() -> BanPlayerDao.existsOrThrow(secondUuid)).thenReturn(true);
            players.when(() -> PlayerRoleDao.findRoleByRoleId(0)).thenReturn(role);
            players.when(() -> PlayerRoleDao.deletePlayerByUUID(firstUuid)).thenReturn(true);
            players.when(() -> PlayerRoleDao.deletePlayerByUUID(secondUuid)).thenReturn(true);

            BanProcessingService.MaintenanceResult result = BanProcessingService.performMaintenance(List.of());
            assertEquals(2, result.notifications().size());
            try (var service = mockStatic(BanProcessingService.class,
                CALLS_REAL_METHODS)) {
                service.when(() -> BanProcessingService.performMaintenance(anyList())).thenReturn(result);
                assertThrows(RuntimeException.class,
                    () -> MaintenanceSchedulerTestable.runMaintenance(plugin, List.of()));
            }
            result.notifications()
                .forEach(notification -> assertFalse(BanProcessingService.consumeIfCurrent(notification)));
            logs.verify(() -> LogWriter.writeError(contains("同期task登録"), any(RuntimeException.class)));
        }
    }

    /**
     * メンテナンス実行時にプレイヤーが既にDB登録されている場合
     */
    @Test
    void testPerformMaintenance_WhenPlayerAlreadyInDb() {
        Player player = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        String name = "PlayerInDB";
        PlayerData existingData = mock(PlayerData.class);

        when(player.getUniqueId()).thenReturn(uuid);
        when(player.getName()).thenReturn(name);

        try (
            var _ = mockStatic(Bukkit.class);
            var mainMock = mockStatic(Main.class);
            var daoMock = mockStatic(PlayerRoleDao.class);
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var logMock = mockStatic(LogWriter.class)) {
            Main pluginMock = mock(Main.class);
            Server serverMock = mock(Server.class);
            PluginManager pluginManagerMock = mock(PluginManager.class);
            mainMock.when(Main::getInstance).thenReturn(pluginMock);
            when(pluginMock.getServer()).thenReturn(serverMock);
            when(serverMock.getPluginManager()).thenReturn(pluginManagerMock);

            daoMock.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(uuid)).thenReturn(existingData);
            cacheMock.when(() -> UserGreetingCacheManager.contains(uuid)).thenReturn(true);

            try (var banMock = mockStatic(BanPlayerDao.class)) {
                banMock.when(BanPlayerDao::getAllOrThrow).thenReturn(List.of());

                MaintenanceSchedulerTestable.runMaintenance(pluginMock,
                    List.<OnlinePlayerSnapshot>of(new OnlinePlayerSnapshot(uuid, name)));
            }

            logMock.verify(() -> LogWriter.writeInfo(contains("定期メンテナンス処理を開始")), atLeastOnce());
            daoMock.verify(() -> PlayerRoleDao.insertPlayerOrThrow(any(), any(), anyInt()), never());
        }
    }

    /**
     * BAN対象でない新規オンラインプレイヤーを登録し、挨拶キャッシュを構築することの確認
     */
    @Test
    void testPerformMaintenance_RegistersNonBannedPlayerAndBuildsCache() {
        Main plugin = mock(Main.class);
        UUID uuid = UUID.randomUUID();
        String name = "NewPlayer";
        try (var players = mockStatic(PlayerRoleDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class);
            var bans = mockStatic(BanPlayerDao.class);
            var logs = mockStatic(LogWriter.class)) {
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(List.of());
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(uuid)).thenReturn(null);
            players.when(() -> PlayerRoleDao.insertPlayerOrThrow(uuid, name, 0)).thenReturn(true);
            cache.when(() -> UserGreetingCacheManager.contains(uuid)).thenReturn(false);
            MaintenanceSchedulerTestable.runMaintenance(plugin,
                List.<OnlinePlayerSnapshot>of(new OnlinePlayerSnapshot(uuid, name)));
            players.verify(() -> PlayerRoleDao.insertPlayerOrThrow(uuid, name, 0));
            cache.verify(() -> UserGreetingCacheManager.buildAndCache(uuid));
            logs.verify(() -> LogWriter.writeInfo(contains("新規登録しました")));
            logs.verify(() -> LogWriter.writeInfo(contains("キャッシュ情報を投入")));
        }
    }

    /**
     * BANプレイヤー削除に失敗する場合（通知は行わない）
     */
    @Test
    void testPerformMaintenance_WhenBanPlayerDeleteFails() {
        UUID uuid = UUID.randomUUID();
        String name = "BanFailPlayer";

        BanPlayerData ban = new BanPlayerData(1, name, 0, uuid, "reason", null);

        try (
            var _ = mockStatic(Bukkit.class);
            var daoMock = mockStatic(PlayerRoleDao.class);
            var banMock = mockStatic(BanPlayerDao.class);
            var dispatcherMock = mockStatic(NotificationDispatcher.class)) {
            banMock.when(BanPlayerDao::getAllOrThrow).thenReturn(List.of(ban));
            banMock.when(() -> BanPlayerDao.existsOrThrow(uuid)).thenReturn(true);
            daoMock.when(() -> PlayerRoleDao.deletePlayerByUUID(uuid)).thenReturn(false);

            MaintenanceSchedulerTestable.runMaintenance(mock(Main.class), List.of());

            dispatcherMock.verify(() -> NotificationDispatcher.broadcastPreparedMessage(anyString()), never());
        }
    }

    /**
     * クリーンアップが正常に実行される場合
     */
    @Test
    void testPerformCleanup() {
        try (
            var configMock = mockStatic(ConfigManager.class);
            var roleDaoMock = mockStatic(PlayerRoleDao.class);
            var logMock = mockStatic(LogWriter.class)) {
            configMock.when(ConfigManager::getCleanupThresholdDays).thenReturn(30);
            roleDaoMock.when(() -> PlayerRoleDao.deleteInactivePlayers(30)).thenReturn(5);

            MaintenanceSchedulerTestable.runCleanup();

            logMock.verify(() -> LogWriter.writeInfo(contains("クリーンアップを開始")));
            logMock.verify(() -> LogWriter.writeInfo(contains("削除件数: 5")));
        }
    }

    /** メインスレッドでUUIDと名前だけをsnapshotする場合 */
    @Test
    void testSnapshotOnlinePlayers() {
        Player player = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(player.getUniqueId()).thenReturn(uuid);
        when(player.getName()).thenReturn("SnapshotPlayer");

        try (var bukkitMock = mockStatic(Bukkit.class)) {
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(List.of(player));

            List<OnlinePlayerSnapshot> snapshots = MaintenanceScheduler.snapshotOnlinePlayers();

            assertEquals(List.<OnlinePlayerSnapshot>of(new OnlinePlayerSnapshot(uuid, "SnapshotPlayer")), snapshots);
        }
    }

    /** online player collectionにnull要素がある場合 */
    @Test
    void testSnapshotOnlinePlayers_NullPlayerFailsFast() {
        List<Player> players = new java.util.ArrayList<>();
        players.add(null);

        try (var bukkitMock = mockStatic(Bukkit.class)) {
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(players);

            NullPointerException exception = assertThrows(
                NullPointerException.class,
                MaintenanceScheduler::snapshotOnlinePlayers);
            assertEquals("Bukkit.getOnlinePlayers() returned a null player", exception.getMessage());
        }
    }

    /**
     * 実行中の重複起動を飛ばし、完了後は次の定期処理を登録できることの確認
     */
    @Test
    void testScheduleMaintenance_SkipsOverlapAndStartsAfterCompletion() {
        Main plugin = mock(Main.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        try (var bukkit = mockStatic(Bukkit.class);
            var logs = mockStatic(LogWriter.class);
            var bans = mockStatic(BanPlayerDao.class)) {
            bukkit.when(Bukkit::getOnlinePlayers).thenReturn(List.of());
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(List.of());
            MaintenanceScheduler.scheduleMaintenance(plugin);
            MaintenanceScheduler.scheduleMaintenance(plugin);
            verify(scheduler, times(1)).runTaskAsynchronously(eq(plugin), any(Runnable.class));
            logs.verify(() -> LogWriter.writeWarn(contains("実行中")));
            var task = ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(eq(plugin), task.capture());
            requireNonNull(task.getValue()).run();
            MaintenanceScheduler.scheduleMaintenance(plugin);
            verify(scheduler, times(2)).runTaskAsynchronously(eq(plugin), any(Runnable.class));
            var allTasks = ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler, times(2)).runTaskAsynchronously(eq(plugin), allTasks.capture());
            requireNonNull(allTasks.getAllValues().get(1)).run();
        }
    }

    /**
     * 一覧作成と非同期処理登録の例外で実行中フラグが残らず、再試行できることの確認
     */
    @Test
    void testScheduleMaintenance_ReleasesGuardAfterSnapshotAndSchedulingFailures() {
        Main plugin = mock(Main.class);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        List<Player> invalid = new java.util.ArrayList<>();
        invalid.add(null);
        try (var bukkit = mockStatic(Bukkit.class);
            var bans = mockStatic(BanPlayerDao.class);
            var _ = mockStatic(LogWriter.class)) {
            bukkit.when(Bukkit::getOnlinePlayers).thenReturn(invalid, List.of(), List.of());
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            bans.when(BanPlayerDao::getAllOrThrow).thenReturn(List.of());
            assertThrows(NullPointerException.class, () -> MaintenanceScheduler.scheduleMaintenance(plugin));
            doThrow(new IllegalStateException("schedule failed"))
                .doReturn(null)
                .when(scheduler).runTaskAsynchronously(eq(plugin), any(Runnable.class));
            assertThrows(IllegalStateException.class, () -> MaintenanceScheduler.scheduleMaintenance(plugin));
            MaintenanceScheduler.scheduleMaintenance(plugin);
            verify(scheduler, times(2)).runTaskAsynchronously(eq(plugin), any(Runnable.class));
            var scheduled = ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler, times(2)).runTaskAsynchronously(eq(plugin), scheduled.capture());
            requireNonNull(scheduled.getAllValues().get(1)).run();
        }
    }

    /**
     * 削除処理の再入を防ぎ、失敗後に実行中フラグを解除することの確認
     */
    @Test
    void testCleanupGuard_IsIndependentAndReleasedAfterFailure() {
        try (var config = mockStatic(ConfigManager.class);
            var dao = mockStatic(PlayerRoleDao.class);
            var logs = mockStatic(LogWriter.class)) {
            config.when(ConfigManager::getCleanupThresholdDays).thenReturn(30);
            dao.when(() -> PlayerRoleDao.deleteInactivePlayers(30)).thenAnswer(_ -> {
                MaintenanceSchedulerTestable.runScheduledCleanup();
                throw new IllegalStateException("cleanup failed");
            }).thenReturn(1);
            assertThrows(RuntimeException.class, MaintenanceSchedulerTestable::runScheduledCleanup);
            logs.verify(() -> LogWriter.writeWarn(contains("クリーンアップ処理が実行中")));
            MaintenanceSchedulerTestable.runScheduledCleanup();
            dao.verify(() -> PlayerRoleDao.deleteInactivePlayers(30), times(2));
        }
    }

    /**
     * メンテナンステスト用のユーティリティクラス
     */
    static class MaintenanceSchedulerTestable extends MaintenanceScheduler {

        /**
         * performMaintenance をリフレクションで実行する場合
         */
        static void runMaintenance(Main plugin, List<OnlinePlayerSnapshot> players) {
            MaintenanceScheduler.performMaintenance(plugin, players);
        }

        /**
         * performCleanup をリフレクションで実行する場合
         */
        static void runCleanup() {
            try {
                var method = MaintenanceScheduler.class.getDeclaredMethod("performCleanup");
                method.setAccessible(true);
                method.invoke(null);
            } catch (Exception e) {
                throw new RuntimeException("Failed to invoke performCleanup via reflection", e);
            }
        }

        /**
         * 実行中フラグの解除を調べるための、削除処理の起動と内部例外の取り出し
         */
        static void runScheduledCleanup() {
            try {
                var method = MaintenanceScheduler.class.getDeclaredMethod("scheduleCleanup");
                method.setAccessible(true);
                method.invoke(null);
            } catch (java.lang.reflect.InvocationTargetException e) {
                throw new RuntimeException(e.getCause());
            } catch (Exception e) {
                throw new RuntimeException(e);
            }
        }

    }

}
