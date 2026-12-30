/*
######################################################################################################################################################
# ファイル   : NotificationDispatcherTest.java
# 
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
# 
######################################################################################################################################################
*/
package com.gamer_iris.notification;

import com.gamer_iris.cache.UserGreetingCacheManager;
import com.gamer_iris.config.ConfigManager;
import com.gamer_iris.model.BanPlayerData;
import com.gamer_iris.model.RoleData;
import com.gamer_iris.repository.PlayerRoleDao;
import com.gamer_iris.logging.LogWriter;
import java.util.Date;
import org.bukkit.Bukkit;
import org.bukkit.entity.Player;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import java.util.Collections;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

/**
 * NotificationDispatcher のユニットテストクラス
 */
class NotificationDispatcherTest {

    private UUID uuid;
    private String name;
    private Player playerMock;

    /**
     * 各テスト前の初期化処理
     */
    @BeforeEach
    void setup() {
        uuid = UUID.randomUUID();
        name = "テストユーザー";
        playerMock = mock(Player.class);
    }

    /**
     * コンストラクタのカバレッジ確認
     */
    @Test
    void testNotificationDispatcherConstructor_CoverageOnly() {
        new NotificationDispatcher();
    }

    /**
     * ログインメッセージがキャッシュから取得できる場合
     */
    @Test
    void testBroadcastLoginMessage_FromCache() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getLoginText(uuid)).thenReturn("ようこそ %s！");
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastLoginMessage(uuid, name);

            verify(playerMock).sendMessage("ようこそ テストユーザー！");
        }
    }

    /**
     * ログインメッセージが再構築後に取得できる場合
     */
    @Test
    void testBroadcastLoginMessage_RebuildCacheSuccess() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getLoginText(uuid))
                .thenReturn(null)
                .thenReturn("再構築ようこそ %s！");
            cacheMock.when(() -> UserGreetingCacheManager.buildAndCache(uuid)).then(_ -> null);
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastLoginMessage(uuid, name);

            verify(playerMock).sendMessage("再構築ようこそ テストユーザー！");
        }
    }

    /**
     * ログインメッセージがデフォルトにフォールバックされる場合
     */
    @Test
    void testBroadcastLoginMessage_UsesDefaultMessage() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var configMock = mockStatic(ConfigManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getLoginText(uuid))
                .thenReturn(null)
                .thenReturn(null);
            cacheMock.when(() -> UserGreetingCacheManager.buildAndCache(uuid)).then(_ -> null);
            configMock.when(ConfigManager::getDefaultLoginMessage).thenReturn("デフォルトようこそ %s！");
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastLoginMessage(uuid, name);

            verify(playerMock).sendMessage("デフォルトようこそ テストユーザー！");
        }
    }

    /**
     * ログアウトメッセージがキャッシュから取得できる場合
     */
    @Test
    void testBroadcastLogoutMessage_FromCache() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getLogoutText(uuid)).thenReturn("さようなら %s");
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastLogoutMessage(uuid, name);

            verify(playerMock).sendMessage("さようなら テストユーザー");
        }
    }

    /**
     * ログアウトメッセージが再構築後に取得できる場合
     */
    @Test
    void testBroadcastLogoutMessage_RebuildCacheSuccess() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getLogoutText(uuid))
                .thenReturn(null)
                .thenReturn("再構築さようなら %s");
            cacheMock.when(() -> UserGreetingCacheManager.buildAndCache(uuid)).then(_ -> null);
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastLogoutMessage(uuid, name);

            verify(playerMock).sendMessage("再構築さようなら テストユーザー");
        }
    }

    /**
     * ログアウトメッセージがデフォルトにフォールバックされる場合
     */
    @Test
    void testBroadcastLogoutMessage_UsesDefaultMessage() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var configMock = mockStatic(ConfigManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getLogoutText(uuid))
                .thenReturn(null)
                .thenReturn(null);
            cacheMock.when(() -> UserGreetingCacheManager.buildAndCache(uuid)).then(_ -> null);
            configMock.when(ConfigManager::getDefaultLogoutMessage).thenReturn("デフォルトさようなら %s");
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastLogoutMessage(uuid, name);

            verify(playerMock).sendMessage("デフォルトさようなら テストユーザー");
        }
    }

    /**
     * キックメッセージがキャッシュから取得できる場合
     */
    @Test
    void testBroadcastKickMessage_FromCache() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getKickText(uuid)).thenReturn("キックされた %s");
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastKickMessage(uuid, name);

            verify(playerMock).sendMessage("キックされた テストユーザー");
        }
    }

    /**
     * キックメッセージが再構築後に取得できる場合
     */
    @Test
    void testBroadcastKickMessage_RebuildCacheSuccess() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getKickText(uuid))
                .thenReturn(null)
                .thenReturn("再構築キック %s");
            cacheMock.when(() -> UserGreetingCacheManager.buildAndCache(uuid)).then(_ -> null);
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastKickMessage(uuid, name);

            verify(playerMock).sendMessage("再構築キック テストユーザー");
        }
    }

    /**
     * キックメッセージがデフォルトにフォールバックされる場合
     */
    @Test
    void testBroadcastKickMessage_UsesDefaultMessage() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var configMock = mockStatic(ConfigManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getKickText(uuid))
                .thenReturn(null)
                .thenReturn(null);
            cacheMock.when(() -> UserGreetingCacheManager.buildAndCache(uuid)).then(_ -> null);
            configMock.when(ConfigManager::getDefaultKickMessage).thenReturn("デフォルトキック %s");
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastKickMessage(uuid, name);

            verify(playerMock).sendMessage("デフォルトキック テストユーザー");
        }
    }

    /**
     * BANメッセージがキャッシュから取得できる場合
     */
    @Test
    void testBroadcastBanMessage_FromCache() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getBanText(uuid)).thenReturn("BANされた %s");
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastBanMessage(uuid, name);

            verify(playerMock).sendMessage("BANされた テストユーザー");
        }
    }

    /**
     * BANメッセージが再構築後に取得できる場合
     */
    @Test
    void testBroadcastBanMessage_RebuildCacheSuccess() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getBanText(uuid))
                .thenReturn(null)
                .thenReturn("再構築BAN %s");
            cacheMock.when(() -> UserGreetingCacheManager.buildAndCache(uuid)).then(_ -> null);
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastBanMessage(uuid, name);

            verify(playerMock).sendMessage("再構築BAN テストユーザー");
        }
    }

    /**
     * BANメッセージがデフォルトにフォールバックされる場合
     */
    @Test
    void testBroadcastBanMessage_UsesDefaultMessage() {
        try (
            var cacheMock = mockStatic(UserGreetingCacheManager.class);
            var configMock = mockStatic(ConfigManager.class);
            var bukkitMock = mockStatic(Bukkit.class)) {

            cacheMock.when(() -> UserGreetingCacheManager.getBanText(uuid))
                .thenReturn(null)
                .thenReturn(null);
            cacheMock.when(() -> UserGreetingCacheManager.buildAndCache(uuid)).then(_ -> null);
            configMock.when(ConfigManager::getDefaultBanMessage).thenReturn("デフォルトBAN %s");
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock));

            NotificationDispatcher.broadcastBanMessage(uuid, name);

            verify(playerMock).sendMessage("デフォルトBAN テストユーザー");
        }
    }

    /**
     * オンラインプレイヤーが存在しない場合のメッセージ送信確認
     */
    @Test
    void testBroadcastMessage_EmptyOnlinePlayers() {
        try (
            var bukkitMock = mockStatic(Bukkit.class);
            var cacheMock = mockStatic(UserGreetingCacheManager.class)) {

            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Collections.emptySet());
            cacheMock.when(() -> UserGreetingCacheManager.getLoginText(uuid)).thenReturn("ようこそ %s！");

            NotificationDispatcher.broadcastLoginMessage(uuid, name);
        }
    }

    /** 準備済みメッセージを複数プレイヤーへ送信する場合 */
    @Test
    void testBroadcastPreparedMessage_MultiplePlayers() {
        Player anotherPlayer = mock(Player.class);
        try (var bukkitMock = mockStatic(Bukkit.class)) {
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(Set.of(playerMock, anotherPlayer));

            NotificationDispatcher.broadcastPreparedMessage("準備済みメッセージ");

            verify(playerMock).sendMessage("準備済みメッセージ");
            verify(anotherPlayer).sendMessage("準備済みメッセージ");
        }
    }

    /** online player collectionにnull要素がある場合 */
    @Test
    void testBroadcastPreparedMessage_NullPlayerFailsFast() {
        List<Player> players = new ArrayList<>();
        players.add(null);

        try (var bukkitMock = mockStatic(Bukkit.class)) {
            bukkitMock.when(Bukkit::getOnlinePlayers).thenReturn(players);

            NullPointerException exception = assertThrows(
                NullPointerException.class,
                () -> NotificationDispatcher.broadcastPreparedMessage("message"));
            assertEquals("Bukkit.getOnlinePlayers() returned a null player", exception.getMessage());
        }
    }

    /**
     * BAN記録に保存したrole 0〜4を使って、削除済みプレイヤーの通知文も解決できることの確認
     */
    @Test
    void testResolveBanMessage_UsesRoleForAllSupportedRoles() {
        try (var roles = mockStatic(PlayerRoleDao.class)) {
            for (int roleId = 0; roleId <= 4; roleId++) {
                int currentRole = roleId;
                RoleData role = new RoleData(1, roleId, "role", "in", "out", "kick",
                    "role-" + roleId + " %s", new Date());
                roles.when(() -> PlayerRoleDao.findRoleByRoleId(currentRole)).thenReturn(role);
                BanPlayerData ban = new BanPlayerData(1, "Target", roleId, uuid, "reason", new Date());
                assertEquals("role-" + roleId + " Target", NotificationDispatcher.resolveBanMessage(ban));
            }
        }
    }

    /**
     * roleが未登録、またはBAN文がnull・空白なら既定文を選ぶことの確認
     */
    @Test
    void testResolveBanMessage_FallsBackForMissingNullAndBlankRoleText() {
        try (var roles = mockStatic(PlayerRoleDao.class);
            var config = mockStatic(ConfigManager.class)) {
            config.when(ConfigManager::getDefaultBanMessage).thenReturn("default %s");
            BanPlayerData missing = new BanPlayerData(1, "Missing", 99, uuid, "reason", new Date());
            roles.when(() -> PlayerRoleDao.findRoleByRoleId(99)).thenReturn(null);
            assertEquals("default Missing", NotificationDispatcher.resolveBanMessage(missing));

            for (int roleId = 100; roleId <= 101; roleId++) {
                int currentRole = roleId;
                String text = roleId == 100 ? null : " ";
                roles.when(() -> PlayerRoleDao.findRoleByRoleId(currentRole)).thenReturn(
                    new RoleData(1, roleId, "role", "in", "out", "kick", text, new Date()));
                BanPlayerData ban = new BanPlayerData(1, "Fallback", roleId, uuid, "reason", new Date());
                assertEquals("default Fallback", NotificationDispatcher.resolveBanMessage(ban));
            }
        }
    }

    /**
     * 不正な書式文字列でも通知処理を止めず、安全な文とエラーログへ切り替えることの確認
     */
    @Test
    void resolveBanMessageFallsBackSafelyForInvalidFormat() {
        BanPlayerData ban = new BanPlayerData(1, "Target", 2, UUID.randomUUID(), "reason", new Date());
        RoleData role = new RoleData(1, 2, "role", "in", "out", "kick", "%q", new Date());
        try (var players = mockStatic(PlayerRoleDao.class);
            var logs = mockStatic(LogWriter.class)) {
            players.when(() -> PlayerRoleDao.findRoleByRoleId(2)).thenReturn(role);
            assertEquals("§c[Greetmate] Target がBANされました。", NotificationDispatcher.resolveBanMessage(ban));
            logs.verify(() -> LogWriter.writeError(contains("format"), any()));
        }
    }
}
