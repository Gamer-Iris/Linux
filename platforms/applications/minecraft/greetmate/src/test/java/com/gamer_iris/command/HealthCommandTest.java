/*
######################################################################################################################################################
# ファイル   : HealthCommandTest.java
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
package com.gamer_iris.command;

import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.Statement;
import org.bukkit.command.Command;
import org.bukkit.command.RemoteConsoleCommandSender;
import org.bukkit.entity.Player;
import org.junit.jupiter.api.Test;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/**
 * 状態応答の権限・情報非表示・DBを使わない照会経路をモックで検証
 */
class HealthCommandTest {
    /**
     * dimensionsの照会がDB接続を開かず、読み込み済みの3ワールドを返すことの確認
     */
    @Test
    void dimensionStatusUsesLoadedWorldsWithoutOpeningDatabase() throws Exception {
        var connections = mock(HealthCommand.ConnectionSupplier.class);
        var sender = mock(RemoteConsoleCommandSender.class);
        new HealthCommand(_ -> true, connections, _ -> true)
            .onCommand(sender, mock(Command.class), "greethealth", new String[]{"dimensions"});
        verify(connections, never()).get();
        verify(sender).sendMessage("LINUX_SETUP_DIMENSIONS:{\"resource\":true,\"resource_nether\":true,\"resource_the_end\":true}");
    }

    /**
     * 未読込のEnd資源ワールドだけfalseになることの確認
     */
    @Test
    void missingDimensionIsReportedAsFalse() {
        var sender = mock(RemoteConsoleCommandSender.class);
        new HealthCommand(_ -> true, () -> null, name -> !name.equals("resource_the_end"))
            .onCommand(sender, mock(Command.class), "greethealth", new String[]{"dimensions"});
        verify(sender).sendMessage("LINUX_SETUP_DIMENSIONS:{\"resource\":true,\"resource_nether\":true,\"resource_the_end\":false}");
    }

    /**
     * プレイヤーからの実行をDBへ接続する前に拒否することの確認
     */
    @Test
    void rejectsPlayersWithoutOpeningDatabase() throws Exception {
        var connections = mock(HealthCommand.ConnectionSupplier.class);
        var sender = mock(Player.class);
        new HealthCommand(_ -> true, connections).onCommand(sender, mock(Command.class), "greethealth", new String[0]);
        verify(connections, never()).get();
        verify(sender).sendMessage("Console only.");
    }

    /**
     * DB接続成功・無効プラグインの応答、問い合わせの時間制限、接続解放の確認
     */
    @Test
    void reportsDisabledPluginAndSuccessfulReadOnlyDatabaseCheck() throws Exception {
        var connection = mock(Connection.class);
        var statement = mock(Statement.class);
        var result = mock(ResultSet.class);
        when(connection.createStatement()).thenReturn(statement);
        when(statement.executeQuery("SELECT 1")).thenReturn(result);
        when(result.next()).thenReturn(true);
        when(result.getInt(1)).thenReturn(1);
        var sender = mock(RemoteConsoleCommandSender.class);
        new HealthCommand(name -> !name.equals("BlueMap"), () -> connection).onCommand(sender, mock(Command.class), "greethealth", new String[0]);
        verify(sender).sendMessage("LINUX_SETUP_HEALTH:{\"database\":true,\"Greetmate\":true,\"BlueMap\":false,\"LuckPerms\":true,\"ViaVersion\":true}");
        verify(statement).setQueryTimeout(5);
        verify(connection).close();
    }

    /**
     * 接続失敗をfalseで返し、例外に含む接続情報を応答へ流さないことの確認
     */
    @Test
    void connectionErrorIsFalseAndExceptionTextIsNotReturned() {
        var sender = mock(RemoteConsoleCommandSender.class);
        new HealthCommand(_ -> true, () -> { throw new Exception("synthetic-private-detail"); })
            .onCommand(sender, mock(Command.class), "greethealth", new String[0]);
        verify(sender).sendMessage(contains("\"database\":false"));
        verify(sender, never()).sendMessage(contains("synthetic-private-detail"));
    }
}
