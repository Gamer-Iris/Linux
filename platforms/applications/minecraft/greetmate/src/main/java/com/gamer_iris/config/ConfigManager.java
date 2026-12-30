/*
######################################################################################################################################################
# ファイル   : ConfigManager.java
# 
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
# 
######################################################################################################################################################
*/
package com.gamer_iris.config;

import com.gamer_iris.Main;
import com.gamer_iris.exception.CriticalException;
import org.bukkit.configuration.file.FileConfiguration;
import java.util.Objects;

/**
 * config.yml を読み込み設定を取得するマネージャークラス
 */
public class ConfigManager {

    private static volatile Settings settings;

    /**
     * 読み込み済み設定値を保持
     *
     * @param cacheExpireSeconds   キャッシュ有効期限
     * @param logRotationHours     ログローテーション間隔
     * @param logRetentionDays     ログ保持日数
     * @param cleanupIntervalHours クリーンアップ間隔
     * @param cleanupThresholdDays クリーンアップ対象日数
     * @param syncIntervalSeconds  DB同期間隔
     * @param defaultLoginMessage  デフォルトログインメッセージ
     * @param defaultLogoutMessage デフォルトログアウトメッセージ
     * @param defaultKickMessage   デフォルトキックメッセージ
     * @param defaultBanMessage    デフォルトBANメッセージ
     */
    private record Settings(int cacheExpireSeconds, int logRotationHours, int logRetentionDays,
        int cleanupIntervalHours, int cleanupThresholdDays, int syncIntervalSeconds,
        String defaultLoginMessage, String defaultLogoutMessage, String defaultKickMessage,
        String defaultBanMessage) {
    }

    /**
     * config.yml を読み込み初期化を行う
     * 
     * @param plugin プラグイン実体
     */
    public static void init(Main plugin) {
        Objects.requireNonNull(plugin, "plugin");
        plugin.saveDefaultConfig();
        FileConfiguration config = plugin.getConfig();
        Settings candidate = new Settings(
            config.getInt("cache.expireSeconds"),
            config.getInt("log.rotationIntervalHours"),
            config.getInt("log.retentionDays"),
            config.getInt("maintenance.cleanupIntervalHours"),
            config.getInt("maintenance.cleanupThresholdDays"),
            config.getInt("maintenance.syncIntervalSeconds"),
            config.getString("default.loginMessage"),
            config.getString("default.logoutMessage"),
            config.getString("default.kickMessage"),
            config.getString("default.banMessage"));

        if (!isValid(candidate)) {
            throw new CriticalException("config.yml に不整値があります。");
        }
        settings = candidate;
    }

    /**
     * キャッシュの有効期限を秒単位で取得
     * 
     * @return 秒数
     */
    public static int getCacheExpireSeconds() {
        return current().cacheExpireSeconds();
    }

    /**
     * ログローテーション間隔を時間単位で取得
     * 
     * @return 時数
     */
    public static int getLogRotationHours() {
        return current().logRotationHours();
    }

    /**
     * ログ保持期間を日数単位で取得
     * 
     * @return 日数
     */
    public static int getLogRetentionDays() {
        return current().logRetentionDays();
    }

    /**
     * クリーンアップ間隔を時間単位で取得
     * 
     * @return 時数
     */
    public static int getCleanupIntervalHours() {
        return current().cleanupIntervalHours();
    }

    /**
     * クリーン対象となる利用者のデータ保持期間を日数単位で取得
     * 
     * @return 日数
     */
    public static int getCleanupThresholdDays() {
        return current().cleanupThresholdDays();
    }

    /**
     * DB同期間隔を秒単位で取得
     * 
     * @return 秒数
     */
    public static int getSyncIntervalSeconds() {
        return current().syncIntervalSeconds();
    }

    /**
     * デフォルトのログインメッセージを取得
     * 
     * @return メッセージ文字列
     */
    public static String getDefaultLoginMessage() {
        return current().defaultLoginMessage();
    }

    /**
     * デフォルトのログアウトメッセージを取得
     * 
     * @return メッセージ文字列
     */
    public static String getDefaultLogoutMessage() {
        return current().defaultLogoutMessage();
    }

    /**
     * デフォルトのキック時メッセージを取得
     * 
     * @return メッセージ文字列
     */
    public static String getDefaultKickMessage() {
        return current().defaultKickMessage();
    }

    /**
     * デフォルトのBAN時メッセージを取得
     * 
     * @return メッセージ文字列
     */
    public static String getDefaultBanMessage() {
        return current().defaultBanMessage();
    }

    /**
     * config.yml に不正な値が含まれていないかを検証
     *
     * @param candidate 検証対象の設定値
     * @return trueなら有効
     */
    private static boolean isValid(Settings candidate) {
        return candidate.cacheExpireSeconds() > 0
            && candidate.logRotationHours() > 0 && candidate.logRotationHours() <= 24
            && candidate.logRetentionDays() >= 1
            && candidate.cleanupIntervalHours() > 0 && candidate.cleanupIntervalHours() <= 24
            && candidate.cleanupThresholdDays() >= 1
            && candidate.syncIntervalSeconds() > 0
            && isPresent(candidate.defaultLoginMessage())
            && isPresent(candidate.defaultLogoutMessage())
            && isPresent(candidate.defaultKickMessage())
            && isPresent(candidate.defaultBanMessage());
    }

    /**
     * 文字列に有効な値が設定されているか確認
     *
     * @param value 検証対象文字列
     * @return nullまたは空白文字列でなければtrue
     */
    private static boolean isPresent(String value) {
        return value != null && !value.trim().isEmpty();
    }

    /**
     * 初期化済みの設定値を取得
     *
     * @return 設定値
     * @throws IllegalStateException 初期化されていない場合
     */
    private static Settings current() {
        Settings current = settings;
        if (current == null) {
            throw new IllegalStateException("ConfigManager has not been initialized");
        }
        return current;
    }

}
