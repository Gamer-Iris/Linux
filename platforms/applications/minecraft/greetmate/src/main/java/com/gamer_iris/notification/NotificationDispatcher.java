/*
######################################################################################################################################################
# ファイル   : NotificationDispatcher.java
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
import org.bukkit.Bukkit;
import org.bukkit.entity.Player;
import java.util.Objects;
import java.util.UUID;
import java.util.IllegalFormatException;
import com.gamer_iris.logging.LogWriter;

/**
 * プレイヤーのアクションに対する通知を発射するクラス
 */
public class NotificationDispatcher {

    /**
     * ログイン時の通知を発射
     * 
     * @param uuid       プレイヤーUUID
     * @param playerName プレイヤー名
     */
    public static void broadcastLoginMessage(UUID uuid, String playerName) {
        String msg = UserGreetingCacheManager.getLoginText(uuid);
        if (msg == null) {
            UserGreetingCacheManager.buildAndCache(uuid);
            String cached = UserGreetingCacheManager.getLoginText(uuid);
            if (cached == null)
                msg = ConfigManager.getDefaultLoginMessage();
            else
                msg = cached;
        }
        broadcastMessage(String.format(msg, playerName));
    }

    /**
     * ログアウト時の通知を発射
     * 
     * @param uuid       プレイヤーUUID
     * @param playerName プレイヤー名
     */
    public static void broadcastLogoutMessage(UUID uuid, String playerName) {
        String msg = UserGreetingCacheManager.getLogoutText(uuid);
        if (msg == null) {
            UserGreetingCacheManager.buildAndCache(uuid);
            String cached = UserGreetingCacheManager.getLogoutText(uuid);
            if (cached == null)
                msg = ConfigManager.getDefaultLogoutMessage();
            else
                msg = cached;
        }
        broadcastMessage(String.format(msg, playerName));
    }

    /**
     * キック時の通知を発射
     * 
     * @param uuid       プレイヤーUUID
     * @param playerName プレイヤー名
     */
    public static void broadcastKickMessage(UUID uuid, String playerName) {
        String msg = UserGreetingCacheManager.getKickText(uuid);
        if (msg == null) {
            UserGreetingCacheManager.buildAndCache(uuid);
            String cached = UserGreetingCacheManager.getKickText(uuid);
            if (cached == null)
                msg = ConfigManager.getDefaultKickMessage();
            else
                msg = cached;
        }
        broadcastMessage(String.format(msg, playerName));
    }

    /**
     * BAN時の通知を発射
     * 
     * @param uuid       プレイヤーUUID
     * @param playerName プレイヤー名
     */
    public static void broadcastBanMessage(UUID uuid, String playerName) {
        broadcastPreparedMessage(resolveBanMessage(uuid, playerName));
    }

    /**
     * BAN通知文字列を解決してformat
     *
     * @param uuid       プレイヤーUUID
     * @param playerName プレイヤー名
     * @return 送信準備済みのBAN通知文字列
     */
    public static String resolveBanMessage(UUID uuid, String playerName) {
        String msg = UserGreetingCacheManager.getBanText(uuid);
        if (msg == null) {
            UserGreetingCacheManager.buildAndCache(uuid);
            String cached = UserGreetingCacheManager.getBanText(uuid);
            if (cached == null)
                msg = ConfigManager.getDefaultBanMessage();
            else
                msg = cached;
        }
        return String.format(msg, playerName);
    }

    /**
     * BAN登録時点で保持したロールから削除後も再現可能な通知文言を解決
     *
     * @param ban BANプレイヤー情報
     * @return 送信準備済みのBAN通知文字列
     */
    public static String resolveBanMessage(BanPlayerData ban) {
        RoleData role = PlayerRoleDao.findRoleByRoleId(ban.getRole());
        String template = role == null ? null : role.getBanText();
        if (template == null || template.isBlank()) {
            template = ConfigManager.getDefaultBanMessage();
        }
        try {
            return String.format(template, ban.getPlayerName());
        } catch (IllegalFormatException e) {
            LogWriter.writeError("[Greetmate] BAN通知文言のformatに失敗しました。", e);
            return "§c[Greetmate] " + ban.getPlayerName() + " がBANされました。";
        }
    }

    /**
     * 指定メッセージを全オンラインプレイヤーに発信
     * 
     * @param message 発信する文字列
     */
    public static void broadcastPreparedMessage(String message) {
        for (Player onlinePlayer : Bukkit.getOnlinePlayers()) {
            Player player = Objects.requireNonNull(
                onlinePlayer,
                "Bukkit.getOnlinePlayers() returned a null player");
            player.sendMessage(message);
        }
    }

    /**
     * 指定メッセージを全オンラインプレイヤーに発信
     *
     * @param message 発信する文字列
     */
    private static void broadcastMessage(String message) {
        broadcastPreparedMessage(message);
    }

}
