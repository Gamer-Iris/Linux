/*
######################################################################################################################################################
# ファイル   : HealthCommand.java
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
package com.gamer_iris.command;

import java.sql.Connection;
import java.util.function.Predicate;
import org.bukkit.command.Command;
import org.bukkit.command.CommandExecutor;
import org.bukkit.command.CommandSender;
import org.bukkit.command.ConsoleCommandSender;
import org.bukkit.command.RemoteConsoleCommandSender;

/** 初期設定とバックアップ検証で使うコンソール専用の読取り状態 */
public final class HealthCommand implements CommandExecutor {
    /**
     * DB接続の作成を呼び出し側へ委ね、接続先情報を状態応答へ含めないための窓口
     */
    @FunctionalInterface
    public interface ConnectionSupplier {
        /**
         * 検査用接続の生成
         *
         * @return 呼び出し元が閉じるJDBC接続
         * @throws Exception 接続を開けない場合
         */
        Connection get() throws Exception;
    }

    private final Predicate<String> enabled;
    private final ConnectionSupplier connections;
    private final Predicate<String> dimensions;

    /**
     * ワールドを照会しない状態検査の生成
     *
     * @param enabled プラグイン名から有効状態を返す関数
     * @param connections 検査用DB接続の供給元
     */
    public HealthCommand(Predicate<String> enabled, ConnectionSupplier connections) {
        this(enabled, connections, _ -> false);
    }

    /**
     * プラグイン・DB・読み込み済みワールドの照会方法の受け取り
     *
     * @param enabled プラグイン名から有効状態を返す関数
     * @param connections 検査用DB接続の供給元
     * @param dimensions ワールド名から読み込み状態を返す関数
     */
    public HealthCommand(Predicate<String> enabled, ConnectionSupplier connections, Predicate<String> dimensions) {
        this.dimensions = dimensions;
        this.enabled = enabled;
        this.connections = connections;
    }

    /**
     * コンソール以外からの実行の拒否と、dimensions指定時のDB接続を伴わないワールド状態の返却
     *
     * @param sender コマンド送信者
     * @param command Bukkitのコマンド定義
     * @param label 入力されたコマンド名
     * @param args dimensionsを指定すると資源ワールドの照会
     * @return 応答済みを表すtrue
     */
    @Override
    public boolean onCommand(CommandSender sender, Command command, String label, String[] args) {
        if (!(sender instanceof ConsoleCommandSender) && !(sender instanceof RemoteConsoleCommandSender)) {
            sender.sendMessage("Console only.");
            return true;
        }
        if (args.length == 1 && args[0].equals("dimensions")) {
            sender.sendMessage("LINUX_SETUP_DIMENSIONS:{\"resource\":" + dimensions.test("resource")
                + ",\"resource_nether\":" + dimensions.test("resource_nether")
                + ",\"resource_the_end\":" + dimensions.test("resource_the_end") + "}");
            return true;
        }
        boolean database = false;
        try (Connection connection = connections.get(); var statement = connection.createStatement()) {
            statement.setQueryTimeout(5);
            try (var result = statement.executeQuery("SELECT 1")) {
                database = result.next() && result.getInt(1) == 1;
            }
        } catch (Exception ignored) {
            // JDBC例外に接続情報が含まれ得るため、状態だけを返す。
        }
        sender.sendMessage("LINUX_SETUP_HEALTH:{\"database\":" + database
            + ",\"Greetmate\":" + enabled.test("Greetmate")
            + ",\"BlueMap\":" + enabled.test("BlueMap")
            + ",\"LuckPerms\":" + enabled.test("LuckPerms")
            + ",\"ViaVersion\":" + enabled.test("ViaVersion") + "}");
        return true;
    }
}
