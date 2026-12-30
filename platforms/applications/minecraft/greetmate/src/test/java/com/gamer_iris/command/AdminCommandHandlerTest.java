/*
######################################################################################################################################################
# ファイル   : AdminCommandHandlerTest.java
# 
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
# 
######################################################################################################################################################
*/
package com.gamer_iris.command;

import com.gamer_iris.Main;
import com.gamer_iris.logging.LogWriter;
import com.gamer_iris.cache.UserGreetingCacheManager;
import com.gamer_iris.notification.NotificationDispatcher;
import com.gamer_iris.model.PlayerData;
import com.gamer_iris.maintenance.BanProcessingService;
import com.gamer_iris.repository.BanPlayerDao;
import com.gamer_iris.repository.PlayerRoleDao;
import org.bukkit.Bukkit;
import org.bukkit.OfflinePlayer;
import org.bukkit.Server;
import org.bukkit.command.Command;
import org.bukkit.command.CommandSender;
import org.bukkit.entity.Player;
import org.bukkit.plugin.PluginManager;
import org.bukkit.scheduler.BukkitScheduler;
import com.gamer_iris.model.RoleData;
import java.util.Date;
import java.util.Set;
import java.nio.file.Path;
import java.util.logging.Logger;
import org.junit.jupiter.api.*;
import org.jspecify.annotations.NonNull;
import org.mockito.MockedStatic;
import java.util.UUID;
import static java.util.Objects.requireNonNull;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/**
 * AdminCommandHandler のユニットテストクラス
 */
class AdminCommandHandlerTest {

    private static AdminCommandHandler handler;
    private static Command command;
    private static MockedStatic<@NonNull Main> mainMock;
    private static Player sender;
    private static UUID playerUUID;

    /**
     * グローバルモック設定
     */
    @BeforeAll
    static void beforeAll() {
        mainMock = mockStatic(Main.class);

        Main dummyMain = mock(Main.class);
        Server dummyServer = mock(Server.class);
        PluginManager dummyPluginManager = mock(PluginManager.class);

        when(dummyServer.getPluginManager()).thenReturn(dummyPluginManager);
        when(dummyServer.isPrimaryThread()).thenReturn(true);
        when(dummyMain.getServer()).thenReturn(dummyServer);

        mainMock.when(Main::getInstance).thenReturn(dummyMain);
        handler = new AdminCommandHandler();
        sender = mock(Player.class);
        command = mock(Command.class);
        playerUUID = UUID.randomUUID();

        when(sender.getUniqueId()).thenReturn(playerUUID);
        LogWriter.init(Path.of(System.getProperty("java.io.tmpdir"), "greetmate-admin-tests"),
            Logger.getLogger("AdminCommandHandlerTest"));
    }

    /**
     * モック解放
     */
    @AfterAll
    static void afterAll() {
        mainMock.close();
    }

    /**
     * 未定義のコマンドが実行された場合
     */
    @Test
    void testUnknownCommand_ReturnsFalse() {
        when(command.getName()).thenReturn("unknown");
        assertFalse(handler.onCommand(sender, command, "unknown", new String[] {}));
    }

    /**
     * greetbanコマンドでBAN対象のロールが不正な場合
     */
    @Test
    void testBanCommand_InvalidRole() {
        when(command.getName()).thenReturn("greetban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(1);

        assertBanAuthorizationRejected(data, "a");
    }

    /**
     * greetbanコマンドが正常に処理される場合
     */
    @Test
    void testBanCommand_Success() {
        when(command.getName()).thenReturn("greetban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);

        String[] args = { "targetPlayer", "Bad", "behavior" };
        UUID targetUUID = UUID.randomUUID();
        OfflinePlayer offlineTarget = mock(OfflinePlayer.class);
        when(offlineTarget.getUniqueId()).thenReturn(targetUUID);
        PlayerData mockData = mock(PlayerData.class);
        when(mockData.getRole()).thenReturn(3);
        clearInvocations(sender);
        RoleData role = new RoleData(1, 3, "role", "in", "out", "kick", "BAN %s", new Date());
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        Player recipient = mock(Player.class);

        try (
            var bukkitMock = mockStatic(Bukkit.class);
            var roleDao = mockStatic(PlayerRoleDao.class);
            var banDao = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class);
            var logWriter = mockStatic(LogWriter.class)) {

            bukkitMock.when(() -> Bukkit.getOfflinePlayer("targetPlayer")).thenReturn(offlineTarget);
            bukkitMock.when(Bukkit::getScheduler).thenReturn(scheduler);
            bukkitMock.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(recipient));
            roleDao.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(any())).thenReturn(mockData);
            roleDao.when(() -> PlayerRoleDao.findRoleByRoleId(3)).thenReturn(role);
            roleDao.when(() -> PlayerRoleDao.deletePlayerByUUID(eq(targetUUID))).thenReturn(true);
            banDao.when(() -> BanPlayerDao.insert(any())).thenReturn(true);
            logWriter.when(() -> LogWriter.writeInfo(anyString())).thenAnswer(_ -> null);

            assertTrue(handler.onCommand(sender, command, "greetban", args));
            roleDao.verifyNoInteractions();
            banDao.verifyNoInteractions();
            verify(sender, never()).sendMessage(anyString());
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();
            verify(sender, never()).sendMessage(anyString());
            verify(recipient, never()).sendMessage(anyString());
            var sync = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTask(any(), sync.capture());
            requireNonNull(sync.getValue()).run();
            roleDao.verify(() -> PlayerRoleDao.deletePlayerByUUID(targetUUID));
            cache.verify(() -> UserGreetingCacheManager.remove(targetUUID));
            verify(recipient).sendMessage("BAN targetPlayer");
            verify(sender).sendMessage(contains("BAN登録しました"));
        }
    }

    /**
     * greetbanコマンドで対象プレイヤーが未登録だった場合
     */
    @Test
    void testBanCommand_TargetDataNull() {
        when(command.getName()).thenReturn("greetban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);

        String[] args = { "targetPlayer", "bad", "behavior" };
        UUID targetUUID = UUID.randomUUID();
        OfflinePlayer offlineTarget = mock(OfflinePlayer.class);
        when(offlineTarget.getUniqueId()).thenReturn(targetUUID);

        PlayerData executorData = mock(PlayerData.class);
        when(executorData.getRole()).thenReturn(3);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class);
            var ban = mockStatic(BanPlayerDao.class);
            var cache = mockStatic(UserGreetingCacheManager.class);
            var log = mockStatic(LogWriter.class)) {
            BukkitScheduler scheduler = mock(BukkitScheduler.class);
            bukkit.when(() -> Bukkit.getOfflinePlayer("targetPlayer")).thenReturn(offlineTarget);
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            dao.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(playerUUID)).thenReturn(executorData);
            dao.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUUID)).thenReturn(null);
            dao.when(() -> PlayerRoleDao.deletePlayerByUUID(targetUUID)).thenReturn(true);
            ban.when(() -> BanPlayerDao.insert(any())).thenReturn(false);
            log.when(() -> LogWriter.writeInfo(any())).thenAnswer(_ -> null);

            assertTrue(handler.onCommand(sender, command, "greetban", args));
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();
            var sync = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTask(any(), sync.capture());
            requireNonNull(sync.getValue()).run();
            dao.verify(() -> PlayerRoleDao.deletePlayerByUUID(targetUUID), never());
            cache.verifyNoInteractions();
            verify(sender).sendMessage(contains("BAN登録に失敗"));
        }
    }

    /**
     * greetbanコマンドの引数が不足している場合
     */
    @Test
    void testBanCommand_TooFewArgs() {
        when(command.getName()).thenReturn("greetban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(4);

        try (
            var roleDao = mockStatic(PlayerRoleDao.class)) {
            roleDao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            assertTrue(handler.onCommand(sender, command, "greetban", new String[] { "a" }));
        }
    }

    /**
     * greetbanコマンドで実行者がパーミッションを持たない場合
     */
    @Test
    void testHandleBan_NoPermission() {
        when(command.getName()).thenReturn("greetban");
        when(sender.hasPermission(anyString())).thenReturn(false);
        assertTrue(handler.onCommand(sender, command, "greetban", new String[] { "target", "reason" }));
    }

    /**
     * greetunbanコマンドで実行者のロールが足りない場合
     */
    @Test
    void testHandleUnban_InsufficientRole() {
        clearInvocations(sender);
        when(command.getName()).thenReturn("greetunban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "targetPlayer" };
        PlayerData mockData = mock(PlayerData.class);
        when(mockData.getRole()).thenReturn(2);

        OfflinePlayer target = mock(OfflinePlayer.class);
        when(target.getUniqueId()).thenReturn(UUID.randomUUID());
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        try (var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getOfflinePlayer("targetPlayer")).thenReturn(target);
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            dao.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(playerUUID)).thenReturn(mockData);
            assertTrue(handler.onCommand(sender, command, "greetunban", args));
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();
            var sync = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTask(any(), sync.capture());
            requireNonNull(sync.getValue()).run();
            verify(sender).sendMessage(contains("ロール3または4"));
        }
    }

    /**
     * greetunbanコマンドで実行者のロールが不足している場合
     */
    @Test
    void testHandleUnban_InvalidRole() {
        clearInvocations(sender);
        when(command.getName()).thenReturn("greetunban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);
        PlayerData mockData = mock(PlayerData.class);
        when(mockData.getRole()).thenReturn(2);

        OfflinePlayer target = mock(OfflinePlayer.class);
        when(target.getUniqueId()).thenReturn(UUID.randomUUID());
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        try (var bukkit = mockStatic(Bukkit.class);
            var roleDao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getOfflinePlayer("targetPlayer")).thenReturn(target);
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            roleDao.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(playerUUID)).thenReturn(mockData);
            assertTrue(handler.onCommand(sender, command, "greetunban", new String[] { "targetPlayer" }));
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();
            var sync = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTask(any(), sync.capture());
            requireNonNull(sync.getValue()).run();
            verify(sender).sendMessage(contains("ロール3または4"));
        }
    }

    /**
     * greetunbanコマンドの引数が不足している場合
     */
    @Test
    void testHandleUnban_TooFewArguments() {
        when(command.getName()).thenReturn("greetunban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);

        PlayerData mockData = mock(PlayerData.class);
        when(mockData.getRole()).thenReturn(4);
        try (
            var dao = mockStatic(PlayerRoleDao.class)) {
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(mockData);
            assertTrue(handler.onCommand(sender, command, "greetunban", new String[] {}));
        }
    }

    /**
     * greetunbanコマンドで削除に失敗する場合
     */
    @Test
    void testUnbanCommand_DeleteFails() {
        when(command.getName()).thenReturn("greetunban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);

        String[] args = { "targetPlayer" };
        UUID targetUUID = UUID.randomUUID();
        OfflinePlayer offlineTarget = mock(OfflinePlayer.class);
        when(offlineTarget.getUniqueId()).thenReturn(targetUUID);
        PlayerData mockData = mock(PlayerData.class);
        when(mockData.getRole()).thenReturn(4);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);

        try (
            var bukkitMock = mockStatic(Bukkit.class);
            var roleDaoMock = mockStatic(PlayerRoleDao.class);
            var banDaoMock = mockStatic(BanPlayerDao.class)) {
            bukkitMock.when(() -> Bukkit.getOfflinePlayer("targetPlayer")).thenReturn(offlineTarget);
            bukkitMock.when(Bukkit::getScheduler).thenReturn(scheduler);
            bukkitMock.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            roleDaoMock.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(playerUUID)).thenReturn(mockData);
            banDaoMock.when(() -> BanPlayerDao.deleteOrThrow(targetUUID)).thenReturn(false);

            assertTrue(handler.onCommand(sender, command, "greetunban", args));
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();
            var sync = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTask(any(), sync.capture());
            requireNonNull(sync.getValue()).run();
            verify(sender).sendMessage(contains("BAN解除に失敗"));
        }
    }

    /**
     * greetunbanコマンドで実行者がパーミッションを持たない場合
     */
    @Test
    void testUnbanCommand_NoPermission() {
        when(command.getName()).thenReturn("greetunban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(false);
        assertTrue(handler.onCommand(sender, command, "greetunban", new String[] { "targetPlayer" }));
    }

    /**
     * greetunbanコマンドで実行者がPlayerでない場合
     */
    @Test
    void testUnbanCommand_NotPlayerSender() {
        CommandSender nonPlayer = mock(CommandSender.class);
        when(command.getName()).thenReturn("greetunban");
        assertTrue(handler.onCommand(nonPlayer, command, "greetunban", new String[] { "targetPlayer" }));
    }

    /**
     * greetunbanコマンドが正常に処理される場合
     */
    @Test
    void testUnbanCommand_Success() {
        when(command.getName()).thenReturn("greetunban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);

        String[] args = { "targetPlayer" };
        UUID targetUUID = UUID.randomUUID();
        OfflinePlayer offlineTarget = mock(OfflinePlayer.class);
        when(offlineTarget.getUniqueId()).thenReturn(targetUUID);
        PlayerData mockData = mock(PlayerData.class);
        when(mockData.getRole()).thenReturn(4);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);

        try (
            var bukkitMock = mockStatic(Bukkit.class);
            var roleDao = mockStatic(PlayerRoleDao.class);
            var banDao = mockStatic(BanPlayerDao.class);
            var logWriter = mockStatic(LogWriter.class)) {

            bukkitMock.when(() -> Bukkit.getOfflinePlayer("targetPlayer")).thenReturn(offlineTarget);
            bukkitMock.when(Bukkit::getScheduler).thenReturn(scheduler);
            bukkitMock.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            roleDao.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(playerUUID)).thenReturn(mockData);
            banDao.when(() -> BanPlayerDao.deleteOrThrow(targetUUID)).thenReturn(true);
            logWriter.when(() -> LogWriter.writeInfo(any())).thenAnswer(_ -> null);

            assertTrue(handler.onCommand(sender, command, "greetunban", args));
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();
            var sync = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTask(any(), sync.capture());
            requireNonNull(sync.getValue()).run();
            verify(sender).sendMessage(contains("BANを解除"));
        }
    }

    /**
     * greetroleコマンドのdelでDELETEに失敗する場合
     */
    @Test
    void testHandleRoleCommand_Delete_FailureToDelete() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");

        String[] args = { "del", "target" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.deletePlayerByUUID(uuid)).thenReturn(false);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのdelで正常に処理される場合
     */
    @Test
    void testHandleRoleCommand_Delete_Success() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");

        String[] args = { "del", "target" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class);
            var logWriter = mockStatic(LogWriter.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.deletePlayerByUUID(uuid)).thenReturn(true);
            logWriter.when(() -> LogWriter.writeInfo(any())).thenAnswer(_ -> null);
            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドの引数が不足している場合
     */
    @Test
    void testHandleRoleCommand_MissingSubcommandArgs() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (var dao = mockStatic(PlayerRoleDao.class)) {
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            assertTrue(handler.onCommand(sender, command, "greetrole", new String[] {}));
        }
    }

    /**
     * greetroleコマンドで実行者が権限を持っていない場合
     */
    @Test
    void testHandleRoleCommand_NoPermission() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(false);

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (var dao = mockStatic(PlayerRoleDao.class)) {
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            assertTrue(handler.onCommand(sender, command, "greetrole", new String[] { "set" }));
        }
    }

    /**
     * greetroleコマンドのregisterで既に登録済みの場合
     */
    @Test
    void testHandleRoleCommand_Register_AlreadyExists() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");

        PlayerData existing = mock(PlayerData.class);

        String[] args = { "register", "target", "2" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(existing);
            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのregisterでINSERTに失敗する場合
     */
    @Test
    void testHandleRoleCommand_Register_FailureToInsert() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");

        String[] args = { "register", "target", "2" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(null);
            dao.when(() -> PlayerRoleDao.insertPlayer(uuid, "target", 2)).thenReturn(false);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのregisterでロール形式が不正な場合
     */
    @Test
    void testHandleRoleCommand_Register_InvalidRoleFormat() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        String[] args = { "register", "target", "notAnInt" };

        assertTrue(handler.onCommand(sender, command, "greetrole", args));
    }

    /**
     * greetroleコマンドのregisterで正常に処理される場合
     */
    @Test
    void testHandleRoleCommand_Register_Success() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");

        String[] args = { "register", "target", "2" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class);
            var logWriter = mockStatic(LogWriter.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(null);
            dao.when(() -> PlayerRoleDao.insertPlayer(uuid, "target", 2)).thenReturn(true);
            logWriter.when(() -> LogWriter.writeInfo(any())).thenAnswer(_ -> null);
            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのsetでINSERTに失敗する場合
     */
    @Test
    void testHandleRoleCommand_Set_InsertFails() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");

        PlayerData existing = mock(PlayerData.class);
        String[] args = { "set", "target", "2" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(existing);
            dao.when(() -> PlayerRoleDao.deletePlayerByUUID(uuid)).thenReturn(true);
            dao.when(() -> PlayerRoleDao.insertPlayer(uuid, "target", 2)).thenReturn(false);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのsetでロール形式が数値でない場合
     */
    @Test
    void testHandleRoleCommand_Set_InvalidRoleFormat() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        String[] args = { "set", "target", "not_a_number" };

        assertTrue(handler.onCommand(sender, command, "greetrole", args));
    }

    /**
     * greetroleコマンドのsetで未登録プレイヤーを対象とした場合
     */
    @Test
    void testHandleRoleCommand_Set_NotRegistered() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");

        String[] args = { "set", "target", "2" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(null);
            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのsetで正常に処理される場合
     */
    @Test
    void testHandleRoleCommand_Set_Success() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");

        PlayerData existing = mock(PlayerData.class);
        String[] args = { "set", "target", "2" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class);
            var logWriter = mockStatic(LogWriter.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(existing);
            dao.when(() -> PlayerRoleDao.deletePlayerByUUID(uuid)).thenReturn(true);
            dao.when(() -> PlayerRoleDao.insertPlayer(uuid, "target", 2)).thenReturn(true);
            logWriter.when(() -> LogWriter.writeInfo(any())).thenAnswer(_ -> null);
            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドの不明なサブコマンドが指定された場合
     */
    @Test
    void testHandleRoleCommand_UnknownSubcommand() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "invalidsub" };

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(4);

        try (var dao = mockStatic(PlayerRoleDao.class)) {
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのsetでロール形式が不正な場合
     */
    @Test
    void testHandleSet_InvalidRoleFormat() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "set", "target", "abc" };

        assertTrue(handler.onCommand(sender, command, "greetrole", args));
    }

    /**
     * greetroleコマンドのsetでロールIDが存在しない場合
     */
    @Test
    void testHandleSet_IsValidRole_EvaluatedFalseBranch() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        String[] args = { "set", "target", "2" };

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(null);
            dao.when(() -> PlayerRoleDao.isValidRole(2)).thenReturn(true);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのsetで指定プレイヤーが登録されていない場合
     */
    @Test
    void testHandleSet_PlayerNotRegistered() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "set", "target", "2" };

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {

            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            dao.when(() -> PlayerRoleDao.isValidRole(2)).thenReturn(true);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(null);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのsetで対象プレイヤーがnullの場合
     */
    @Test
    void testHandleSet_PlayerNull() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "set", "target", "2" };

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(null);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのsetで引数が不足している場合
     */
    @Test
    void testHandleSet_TooFewArgs() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (var dao = mockStatic(PlayerRoleDao.class)) {
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            assertTrue(handler.onCommand(sender, command, "greetrole", new String[] { "set" }));
        }
    }

    /**
     * greetroleコマンドのsetでロール更新に失敗した場合
     */
    @Test
    void testHandleSet_UpdateFails() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "set", "target", "2" };

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);

        PlayerData executorData = mock(PlayerData.class);
        when(executorData.getRole()).thenReturn(3);
        PlayerData targetData = mock(PlayerData.class);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {

            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(executorData);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(targetData);
            dao.when(() -> PlayerRoleDao.isValidRole(2)).thenReturn(true);
            dao.when(() -> PlayerRoleDao.updatePlayerRoleByUUID(uuid, 2)).thenReturn(false);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのsetで登録済みかつ削除に失敗する場合
     */
    @Test
    void testHandleSet_UpdateFails_Registered() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");

        PlayerData existing = mock(PlayerData.class);
        String[] args = { "set", "target", "2" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(existing);
            dao.when(() -> PlayerRoleDao.deletePlayerByUUID(uuid)).thenReturn(false);
            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのsetでロール更新に成功した場合
     */
    @Test
    void testHandleSet_UpdateSuccess() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "set", "target", "2" };

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);

        PlayerData executorData = mock(PlayerData.class);
        when(executorData.getRole()).thenReturn(4);
        PlayerData targetData = mock(PlayerData.class);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class);
            var log = mockStatic(LogWriter.class)) {

            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(executorData);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(targetData);
            dao.when(() -> PlayerRoleDao.isValidRole(2)).thenReturn(true);
            dao.when(() -> PlayerRoleDao.updatePlayerRoleByUUID(uuid, 2)).thenReturn(true);
            log.when(() -> LogWriter.writeInfo(any())).thenAnswer(_ -> null);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * handleRegisterで既に登録済みのプレイヤーが指定された場合
     */
    @Test
    void testHandleRegister_AlreadyExists() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "register", "target", "2" };

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);

        PlayerData existing = mock(PlayerData.class);

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {

            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            dao.when(() -> PlayerRoleDao.isValidRole(2)).thenReturn(true);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(existing);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのregisterでinsertPlayerがfalseを返す場合（カバレッジ用）
     */
    @Test
    void testHandleRegister_InsertFails_Cover() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "register", "target", "2" };

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);

        PlayerData executorData = mock(PlayerData.class);
        when(executorData.getRole()).thenReturn(3);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {

            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(executorData);
            dao.when(() -> PlayerRoleDao.isValidRole(2)).thenReturn(true);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(null);
            dao.when(() -> PlayerRoleDao.insertPlayer(uuid, "target", 2)).thenReturn(false);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのregisterでプレイヤー登録に成功した場合
     */
    @Test
    void testHandleRegister_InsertSuccess() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "register", "target", "2" };

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);

        PlayerData executorData = mock(PlayerData.class);
        when(executorData.getRole()).thenReturn(4);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class);
            var log = mockStatic(LogWriter.class)) {

            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(executorData);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(uuid)).thenReturn(null);
            dao.when(() -> PlayerRoleDao.isValidRole(2)).thenReturn(true);
            dao.when(() -> PlayerRoleDao.insertPlayer(uuid, "target", 2)).thenReturn(true);
            log.when(() -> LogWriter.writeInfo(any())).thenAnswer(_ -> null);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのregisterでロール形式が不正な場合
     */
    @Test
    void testHandleRegister_InvalidRoleFormat() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "register", "target", "notNumber" };

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(4);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            Player target = mock(Player.class);
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのregisterで対象プレイヤーがnullの場合
     */
    @Test
    void testHandleRegister_PlayerNull() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "register", "target", "2" };

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(4);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(null);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのregisterでプレイヤーが取得できなかった場合
     */
    @Test
    void testHandleRegister_PlayerIsNull() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "register", "target", "2" };

        PlayerData executorData = mock(PlayerData.class);
        when(executorData.getRole()).thenReturn(3);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {

            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(null);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(executorData);
            dao.when(() -> PlayerRoleDao.isValidRole(2)).thenReturn(true);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのregisterで引数が不足している場合
     */
    @Test
    void testHandleRegister_TooFewArgs() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (var dao = mockStatic(PlayerRoleDao.class)) {
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            assertTrue(handler.onCommand(sender, command, "greetrole", new String[] { "register" }));
        }
    }

    /**
     * greetroleコマンドのdelで削除に失敗する場合
     */
    @Test
    void testHandleDelete_DeleteFails() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);
        when(target.getName()).thenReturn("target");
        String[] args = { "del", "target" };

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.deletePlayerByUUID(uuid)).thenReturn(false);

            PlayerData executorData = mock(PlayerData.class);
            when(executorData.getRole()).thenReturn(3);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(executorData);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのdelでプレイヤー情報削除に成功した場合
     */
    @Test
    void testHandleDelete_DeleteSuccess() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "del", "target" };

        Player target = mock(Player.class);
        UUID uuid = UUID.randomUUID();
        when(target.getUniqueId()).thenReturn(uuid);

        PlayerData executorData = mock(PlayerData.class);
        when(executorData.getRole()).thenReturn(3);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class);
            var log = mockStatic(LogWriter.class)) {

            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(executorData);
            dao.when(() -> PlayerRoleDao.deletePlayerByUUID(uuid)).thenReturn(true);
            log.when(() -> LogWriter.writeInfo(any())).thenAnswer(_ -> null);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのdelで対象プレイヤーがnullの場合
     */
    @Test
    void testHandleDelete_PlayerNull() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        String[] args = { "del", "target" };

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (
            var bukkit = mockStatic(Bukkit.class);
            var dao = mockStatic(PlayerRoleDao.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(null);
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);

            assertTrue(handler.onCommand(sender, command, "greetrole", args));
        }
    }

    /**
     * greetroleコマンドのdelで引数が不足している場合
     */
    @Test
    void testHandleDelete_TooFewArgs() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);

        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);

        try (var dao = mockStatic(PlayerRoleDao.class)) {
            dao.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            assertTrue(handler.onCommand(sender, command, "greetrole", new String[] { "del" }));
        }
    }

    /**
     * greetroleコマンドで実行者がパーミッションを持たない場合
     */
    @Test
    void testHasPermission_False() {
        CommandSender noPerm = mock(CommandSender.class);
        when(noPerm.hasPermission(anyString())).thenReturn(false);
        when(command.getName()).thenReturn("greetrole");
        assertTrue(handler.onCommand(noPerm, command, "greetrole", new String[] { "set" }));
    }

    /**
     * 実行者がPlayerでない場合
     */
    @Test
    void testValidatePlayerSender_NotPlayer() {
        CommandSender consoleSender = mock(CommandSender.class);
        when(command.getName()).thenReturn("greetban");
        assertTrue(handler.onCommand(consoleSender, command, "greetban", new String[] { "a", "b" }));
    }

    /**
     * greetbanコマンドでプレイヤーデータがnullの場合
     */
    @Test
    void testHasRequiredRole_DataNull() {
        when(command.getName()).thenReturn("greetban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);

        assertBanAuthorizationRejected(null, "a");
    }

    /**
     * greetbanコマンドで実行者のロールが無効な場合
     */
    @Test
    void testHasRequiredRole_FailsWithInvalidRole() {
        when(command.getName()).thenReturn("greetban");
        when(sender.getUniqueId()).thenReturn(playerUUID);
        when(sender.hasPermission(anyString())).thenReturn(true);

        PlayerData mockData = mock(PlayerData.class);
        when(mockData.getRole()).thenReturn(999);

        assertBanAuthorizationRejected(mockData, "target");
    }

    /**
     * greetroleコマンドの引数が不足している場合
     */
    @Test
    void testValidateArgsLength_TooFew() {
        when(command.getName()).thenReturn("greetrole");
        when(sender.hasPermission(anyString())).thenReturn(true);
        assertTrue(handler.onCommand(sender, command, "greetrole", new String[] {}));
    }

    /**
     * DBの実行者情報でBAN権限を拒否し、BAN記録へ触れず同期側で案内することの確認
     *
     * @param senderData 権限不足または未登録を表すプレイヤー情報
     * @param targetName BAN対象として渡す名前
     */
    private void assertBanAuthorizationRejected(PlayerData senderData, String targetName) {
        OfflinePlayer target = mock(OfflinePlayer.class);
        when(target.getUniqueId()).thenReturn(UUID.randomUUID());
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        clearInvocations(sender);
        try (var bukkit = mockStatic(Bukkit.class);
            var players = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var _ = mockStatic(LogWriter.class)) {
            bukkit.when(() -> Bukkit.getOfflinePlayer(targetName)).thenReturn(target);
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            players.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(playerUUID)).thenReturn(senderData);
            assertTrue(handler.onCommand(sender, command, "greetban", new String[] { targetName, "reason" }));
            players.verifyNoInteractions();
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();
            bans.verifyNoInteractions();
            var sync = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTask(any(), sync.capture());
            requireNonNull(sync.getValue()).run();
            verify(sender).sendMessage(contains("ロール3または4"));
        }
    }

    /**
     * 後続処理待ちの案内を確認し、退出した実行者には各結果の個人通知を送らないことの確認
     */
    @Test
    void testCompleteBanCommand_PendingAndOfflineSenderPaths() throws Exception {
        clearInvocations(sender);
        try (var bukkit = mockStatic(Bukkit.class);
            var logs = mockStatic(LogWriter.class)) {
            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            invokeComplete(new BanProcessingService.CommandResult(BanProcessingService.Status.PENDING, null));
            verify(sender).sendMessage(contains("後続処理"));
            logs.verify(() -> LogWriter.writeWarn(contains("後続処理待ち")));

            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(null);
            bukkit.when(Bukkit::getOnlinePlayers).thenReturn(Set.of());
            invokeComplete(new BanProcessingService.CommandResult(BanProcessingService.Status.COMPLETED,
                new BanProcessingService.PreparedNotification(UUID.randomUUID(), Long.MIN_VALUE, "BAN Target")));
            invokeComplete(new BanProcessingService.CommandResult(BanProcessingService.Status.PENDING, null));
            invokeComplete(new BanProcessingService.CommandResult(BanProcessingService.Status.INSERT_FAILED, null));
            invokeComplete(new BanProcessingService.CommandResult(BanProcessingService.Status.NOT_AUTHORIZED, null));
            invokeComplete(new BanProcessingService.CommandResult(BanProcessingService.Status.INTERNAL_ERROR, null));
            verify(sender, times(1)).sendMessage(anyString());
        }
    }

    /**
     * 非公開のBAN結果通知を直接呼び、非同期処理後の状態変化を再現
     *
     * @param result 通知へ渡す完了・保留・失敗の結果
     * @throws Exception メソッドの取得または呼び出しに失敗した場合
     */
    private void invokeComplete(BanProcessingService.CommandResult result) throws Exception {
        var method = AdminCommandHandler.class.getDeclaredMethod("completeBanCommand", UUID.class,
            String.class, String.class, BanProcessingService.CommandResult.class);
        method.setAccessible(true);
        method.invoke(handler, playerUUID, "Target", "reason", result);
    }

    /**
     * BAN完了後から通知までの間に解除されたら、古い成功通知と全体通知を送らないことの確認
     */
    @Test
    void testCompletedBanCallbackAfterActualUnbanDoesNotBroadcastStaleNotification() throws Exception {
        clearInvocations(sender);
        UUID targetUuid = UUID.randomUUID();
        PlayerData administrator = mock(PlayerData.class);
        when(administrator.getRole()).thenReturn(3);
        RoleData role = new RoleData(0, 0, "default", "in", "out", "kick", "BAN %s", new Date());

        try (var roles = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var _ = mockStatic(UserGreetingCacheManager.class);
            var notifications = mockStatic(NotificationDispatcher.class,
                CALLS_REAL_METHODS);
            var bukkit = mockStatic(Bukkit.class);
            var logs = mockStatic(LogWriter.class)) {
            roles.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(playerUUID)).thenReturn(administrator);
            roles.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(null);
            roles.when(() -> PlayerRoleDao.findRoleByRoleId(0)).thenReturn(role);
            bans.when(() -> BanPlayerDao.insert(any())).thenReturn(true);
            bans.when(() -> BanPlayerDao.deleteOrThrow(targetUuid)).thenReturn(true);

            BanProcessingService.CommandResult result = BanProcessingService.register(
                new BanProcessingService.CommandRequest(playerUUID, targetUuid, "Target", "reason"));
            assertEquals(BanProcessingService.Status.COMPLETED, result.status());
            assertEquals(BanProcessingService.UnbanResult.COMPLETED,
                BanProcessingService.unban(new BanProcessingService.UnbanRequest(playerUUID, targetUuid)));

            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            invokeComplete(result);

            notifications.verify(() -> NotificationDispatcher.broadcastPreparedMessage(anyString()), never());
            verify(sender, never()).sendMessage(contains("BAN登録しました"));
            logs.verify(() -> LogWriter.writeInfo(contains("BAN登録:")), never());
            logs.verify(() -> LogWriter.writeWarn(contains("通知を取り消しました")));
        }
    }

    /**
     * BAN自体が成功しても同期通知の登録に失敗したら、通知トークンを破棄することの確認
     */
    @Test
    void testSuccessfulRegisterTokenIsDiscardedWhenSyncCallbackRegistrationFails() {
        UUID targetUuid = UUID.randomUUID();
        PlayerData administrator = mock(PlayerData.class);
        when(administrator.getRole()).thenReturn(3);
        RoleData role = new RoleData(0, 0, "default", "in", "out", "kick", "BAN %s", new Date());
        BanProcessingService.CommandResult completed;
        try (var roles = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var _ = mockStatic(UserGreetingCacheManager.class)) {
            roles.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(playerUUID)).thenReturn(administrator);
            roles.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(null);
            roles.when(() -> PlayerRoleDao.findRoleByRoleId(0)).thenReturn(role);
            bans.when(() -> BanPlayerDao.insert(any())).thenReturn(true);
            completed = BanProcessingService.register(
                new BanProcessingService.CommandRequest(playerUUID, targetUuid, "Target", "reason"));
        }

        when(command.getName()).thenReturn("greetban");
        when(sender.hasPermission(anyString())).thenReturn(true);
        OfflinePlayer target = mock(OfflinePlayer.class);
        when(target.getUniqueId()).thenReturn(targetUuid);
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        when(scheduler.runTask(any(), any(Runnable.class))).thenThrow(new RuntimeException("schedule"));
        try (var bukkit = mockStatic(Bukkit.class);
            var service = mockStatic(BanProcessingService.class, CALLS_REAL_METHODS);
            var logs = mockStatic(LogWriter.class)) {
            bukkit.when(() -> Bukkit.getOfflinePlayer("Target")).thenReturn(target);
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            service.when(() -> BanProcessingService.register(any())).thenReturn(completed);

            assertTrue(handler.onCommand(sender, command, "greetban", new String[] { "Target", "reason" }));
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();

            assertFalse(BanProcessingService.consumeIfCurrent(completed.notification()));
            logs.verify(() -> LogWriter.writeError(contains("同期通知登録"), any(RuntimeException.class)));
        }
    }

    /**
     * 実行者の退出後でも現在有効なBAN結果は全員に通知できることの確認
     */
    @Test
    void testCompletedBanBroadcastsWithoutSuccessMessageWhenSenderLoggedOut() throws Exception {
        UUID targetUuid = UUID.randomUUID();
        PlayerData administrator = mock(PlayerData.class);
        when(administrator.getRole()).thenReturn(3);
        RoleData role = new RoleData(0, 0, "default", "in", "out", "kick", "BAN %s", new Date());
        try (var roles = mockStatic(PlayerRoleDao.class);
            var bans = mockStatic(BanPlayerDao.class);
            var _ = mockStatic(UserGreetingCacheManager.class);
            var notifications = mockStatic(NotificationDispatcher.class,
                CALLS_REAL_METHODS);
            var bukkit = mockStatic(Bukkit.class)) {
            roles.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(playerUUID)).thenReturn(administrator);
            roles.when(() -> PlayerRoleDao.findPlayerByUUIDOrThrow(targetUuid)).thenReturn(null);
            roles.when(() -> PlayerRoleDao.findRoleByRoleId(0)).thenReturn(role);
            bans.when(() -> BanPlayerDao.insert(any())).thenReturn(true);
            var result = BanProcessingService.register(
                new BanProcessingService.CommandRequest(playerUUID, targetUuid, "Target", "reason"));
            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(null);

            invokeComplete(result);

            notifications.verify(() -> NotificationDispatcher.broadcastPreparedMessage("BAN Target"));
        }
    }

    /**
     * オンライン実行者へBAN解除の内部障害を伝えることの確認
     */
    @Test
    void testCompleteUnbanInternalError() throws Exception {
        clearInvocations(sender);
        try (var bukkit = mockStatic(Bukkit.class)) {
            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            var method = AdminCommandHandler.class.getDeclaredMethod("completeUnbanCommand", UUID.class,
                String.class, BanProcessingService.UnbanResult.class);
            method.setAccessible(true);
            method.invoke(handler, playerUUID, "Target", BanProcessingService.UnbanResult.INTERNAL_ERROR);
            verify(sender).sendMessage(contains("エラー"));
        }
    }

    /**
     * オンライン実行者へBAN登録の内部障害を伝えることの確認
     */
    @Test
    void testCompleteBanInternalErrorForOnlineSender() throws Exception {
        clearInvocations(sender);
        try (var bukkit = mockStatic(Bukkit.class)) {
            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(sender);
            invokeComplete(new BanProcessingService.CommandResult(BanProcessingService.Status.INTERNAL_ERROR, null));
            verify(sender).sendMessage(contains("BAN処理中にエラー"));
        }
    }

    /**
     * 解除の全結果について、退出した実行者を参照しても例外を起こさないことの確認
     */
    @Test
    void testCompleteUnbanAllStatusesWhenSenderLoggedOut() throws Exception {
        try (var bukkit = mockStatic(Bukkit.class)) {
            bukkit.when(() -> Bukkit.getPlayer(playerUUID)).thenReturn(null);
            var method = AdminCommandHandler.class.getDeclaredMethod("completeUnbanCommand", UUID.class,
                String.class, BanProcessingService.UnbanResult.class);
            method.setAccessible(true);
            for (var result : BanProcessingService.UnbanResult.values()) {
                method.invoke(handler, playerUUID, "Target", result);
            }
        }
    }

    /**
     * DB上のrole 4に管理操作を認めることの確認
     */
    @Test
    void testHasRequiredRoleAcceptsRoleFour() throws Exception {
        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(4);
        try (var players = mockStatic(PlayerRoleDao.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            var method = AdminCommandHandler.class.getDeclaredMethod("hasRequiredRole", Player.class);
            method.setAccessible(true);
            assertTrue((boolean) method.invoke(handler, sender));
        }
    }

    /**
     * DB上のrole 3に管理操作を認めることの確認
     */
    @Test
    void testHasRequiredRoleAcceptsRoleThree() throws Exception {
        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(3);
        try (var players = mockStatic(PlayerRoleDao.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            var method = AdminCommandHandler.class.getDeclaredMethod("hasRequiredRole", Player.class);
            method.setAccessible(true);
            assertTrue((boolean) method.invoke(handler, sender));
        }
    }

    /**
     * DBに実行者が未登録なら管理操作を拒否することの確認
     */
    @Test
    void testHasRequiredRoleRejectsMissingPlayerData() throws Exception {
        try (var players = mockStatic(PlayerRoleDao.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(null);
            var method = AdminCommandHandler.class.getDeclaredMethod("hasRequiredRole", Player.class);
            method.setAccessible(true);
            assertFalse((boolean) method.invoke(handler, sender));
        }
    }

    /**
     * DB上のrole 2には管理操作を認めないことの確認
     */
    @Test
    void testHasRequiredRoleRejectsRoleTwo() throws Exception {
        PlayerData data = mock(PlayerData.class);
        when(data.getRole()).thenReturn(2);
        try (var players = mockStatic(PlayerRoleDao.class)) {
            players.when(() -> PlayerRoleDao.findPlayerByUUID(playerUUID)).thenReturn(data);
            var method = AdminCommandHandler.class.getDeclaredMethod("hasRequiredRole", Player.class);
            method.setAccessible(true);
            assertFalse((boolean) method.invoke(handler, sender));
        }
    }

    /**
     * BAN登録の非同期処理と同期通知の登録を連続して失敗させ、両方の障害が記録されることの確認
     */
    @Test
    void testBanAsyncRuntimeAndSyncScheduleFailureAreLogged() {
        when(command.getName()).thenReturn("greetban");
        when(sender.hasPermission(anyString())).thenReturn(true);
        OfflinePlayer target = mock(OfflinePlayer.class);
        when(target.getUniqueId()).thenReturn(UUID.randomUUID());
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        try (var bukkit = mockStatic(Bukkit.class);
            var service = mockStatic(BanProcessingService.class);
            var logs = mockStatic(LogWriter.class)) {
            bukkit.when(() -> Bukkit.getOfflinePlayer("Target")).thenReturn(target);
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            service.when(() -> BanProcessingService.register(any())).thenThrow(new RuntimeException("boom"));
            when(scheduler.runTask(any(), any(Runnable.class))).thenThrow(new RuntimeException("schedule"));
            assertTrue(handler.onCommand(sender, command, "greetban", new String[] { "Target", "reason" }));
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();
            logs.verify(() -> LogWriter.writeError(contains("BAN処理中"), any(RuntimeException.class)));
            logs.verify(() -> LogWriter.writeError(contains("同期通知登録"), any(RuntimeException.class)));
        }
    }

    /**
     * BAN解除の非同期処理と同期通知の登録を連続して失敗させ、両方の障害が記録されることの確認
     */
    @Test
    void testUnbanAsyncRuntimeAndSyncScheduleFailureAreLogged() {
        when(command.getName()).thenReturn("greetunban");
        when(sender.hasPermission(anyString())).thenReturn(true);
        OfflinePlayer target = mock(OfflinePlayer.class);
        when(target.getUniqueId()).thenReturn(UUID.randomUUID());
        BukkitScheduler scheduler = mock(BukkitScheduler.class);
        try (var bukkit = mockStatic(Bukkit.class);
            var service = mockStatic(BanProcessingService.class);
            var logs = mockStatic(LogWriter.class)) {
            bukkit.when(() -> Bukkit.getOfflinePlayer("Target")).thenReturn(target);
            bukkit.when(Bukkit::getScheduler).thenReturn(scheduler);
            service.when(() -> BanProcessingService.unban(any())).thenThrow(new RuntimeException("boom"));
            when(scheduler.runTask(any(), any(Runnable.class))).thenThrow(new RuntimeException("schedule"));
            assertTrue(handler.onCommand(sender, command, "greetunban", new String[] { "Target" }));
            var async = org.mockito.ArgumentCaptor.forClass(Runnable.class);
            verify(scheduler).runTaskAsynchronously(any(), async.capture());
            requireNonNull(async.getValue()).run();
            logs.verify(() -> LogWriter.writeError(contains("BAN解除処理中"), any(RuntimeException.class)));
            logs.verify(() -> LogWriter.writeError(contains("同期通知登録"), any(RuntimeException.class)));
        }
    }

    /**
     * getPlayerOrAbortでプレイヤーが正常に取得できる場合
     */
    @Test
    void testGetPlayerOrAbort_Success() {
        Player target = mock(Player.class);

        try (var bukkit = mockStatic(Bukkit.class)) {
            bukkit.when(() -> Bukkit.getPlayerExact("target")).thenReturn(target);
            assertNotNull(handler.getPlayerOrAbort(sender, "target"));
        }
    }

}
