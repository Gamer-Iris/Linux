/*
######################################################################################################################################################
# ファイル   : PlayerRoleDaoTest.java
# 
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
# 
######################################################################################################################################################
*/
package com.gamer_iris.repository;

import com.gamer_iris.Main;
import com.gamer_iris.database.DatabaseProvider;
import com.gamer_iris.exception.CriticalException;
import com.gamer_iris.exception.ErrorHandler;
import com.gamer_iris.logging.LogWriter;
import com.gamer_iris.model.PlayerData;
import com.gamer_iris.model.RoleData;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import java.sql.*;
import java.util.List;
import java.util.UUID;
import java.nio.file.Path;
import java.util.logging.Logger;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.contains;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.*;

/**
 * PlayerRoleDao のユニットテストクラス
 */
class PlayerRoleDaoTest {

    private Connection conn;
    private PreparedStatement stmt;
    private ResultSet rs;
    private UUID uuid;

    /**
     * 各テスト前の初期化処理
     */
    @BeforeEach
    void setup() throws Exception {
        conn = mock(Connection.class);
        stmt = mock(PreparedStatement.class);
        rs = mock(ResultSet.class);
        uuid = UUID.randomUUID();
        LogWriter.init(Path.of(System.getProperty("java.io.tmpdir"), "greetmate-player-role-tests"),
            Logger.getLogger("PlayerRoleDaoTest"));
    }

    /**
     * コンストラクタのカバレッジ確認
     */
    @Test
    void testPlayerRoleDaoConstructor_CoverageOnly() {
        new PlayerRoleDao();
    }

    /**
     * UUIDからプレイヤーが見つかる場合
     */
    @Test
    void testFindPlayerByUUID_ReturnsPlayer() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(true);
        when(rs.getInt("id")).thenReturn(1);
        when(rs.getString("player_name")).thenReturn("テストマン");
        when(rs.getInt("role")).thenReturn(2);
        when(rs.getTimestamp("update_time")).thenReturn(new Timestamp(System.currentTimeMillis()));

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            PlayerData data = PlayerRoleDao.findPlayerByUUID(uuid);
            assertNotNull(data);
            assertEquals("テストマン", data.getPlayerName());
            verify(rs).close();
            verify(stmt).close();
            verify(conn).close();
        }
    }

    /**
     * UUIDを束縛する途中の障害でも文と接続を閉じ、検索を始めないことの確認
     */
    @Test
    void testFindPlayerByUUID_SetStringFailureClosesStatementAndConnection() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        doThrow(new SQLException("bind failed")).when(stmt).setString(1, uuid.toString());

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);

            assertNull(PlayerRoleDao.findPlayerByUUID(uuid));
            verify(stmt).close();
            verify(conn).close();
            verify(stmt, never()).executeQuery();
        }
    }

    /**
     * roleを束縛する途中の障害でも文と接続を閉じ、検索を始めないことの確認
     */
    @Test
    void testFindRoleByRoleId_SetIntFailureClosesStatementAndConnection() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        doThrow(new SQLException("bind failed")).when(stmt).setInt(1, 3);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);

            assertNull(PlayerRoleDao.findRoleByRoleId(3));
            verify(stmt).close();
            verify(conn).close();
            verify(stmt, never()).executeQuery();
        }
    }

    /**
     * UUIDからプレイヤーが見つからない場合
     */
    @Test
    void testFindPlayerByUUID_NotFound() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(false);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            PlayerData data = PlayerRoleDao.findPlayerByUUID(uuid);
            assertNull(data);
            verify(rs).close();
            verify(stmt).close();
            verify(conn).close();
        }
    }

    /**
     * UUID検索時にSQLExceptionが発生する場合
     */
    @Test
    void testFindPlayerByUUID_SQLException() throws Exception {
        try (
            var dbMock = mockStatic(DatabaseProvider.class);
            var errorHandlerMock = mockStatic(ErrorHandler.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenThrow(new SQLException("DB Error"));
            errorHandlerMock.when(() -> ErrorHandler.handleCriticalError(any(), anyString(), any()))
                .thenAnswer(_ -> null);

            PlayerData data = PlayerRoleDao.findPlayerByUUID(uuid);
            assertNull(data);
        }
    }

    /**
     * UUID検索時にCriticalExceptionが発生する場合
     */
    @Test
    void testFindPlayerByUUID_CriticalException() throws Exception {
        UUID uuid = UUID.randomUUID();

        try (var dbMock = mockStatic(DatabaseProvider.class);
            var errorMock = mockStatic(ErrorHandler.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenThrow(new CriticalException("critical error"));
            errorMock.when(() -> ErrorHandler.handleCriticalError(any(), anyString(), any())).thenAnswer(_ -> null);

            assertNull(PlayerRoleDao.findPlayerByUUID(uuid));
        }
    }

    /**
     * プレイヤーの登録に成功する場合
     */
    @Test
    void testInsertPlayer_Success() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeUpdate()).thenReturn(1);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            boolean result = PlayerRoleDao.insertPlayer(uuid, "TestInsert", 3);
            assertTrue(result);
        }
    }

    /**
     * プレイヤーの登録に失敗する場合
     */
    @Test
    void testInsertPlayer_Failure() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeUpdate()).thenReturn(0);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            boolean result = PlayerRoleDao.insertPlayer(uuid, "Test", 1);
            assertFalse(result);
        }
    }

    /**
     * プレイヤー登録時にSQLExceptionが発生する場合
     */
    @Test
    void testInsertPlayer_SQLException() throws Exception {
        UUID uuid = UUID.randomUUID();
        Connection mockConn = mock(Connection.class);

        try (
            var dbMock = mockStatic(DatabaseProvider.class);
            var errorHandlerMock = mockStatic(ErrorHandler.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(mockConn);
            when(mockConn.prepareStatement(any())).thenThrow(new SQLException("Insert error"));
            errorHandlerMock.when(() -> ErrorHandler.handleCriticalError(any(), any(), any())).thenAnswer(_ -> null);

            boolean result = PlayerRoleDao.insertPlayer(uuid, "target", 2);
            assertFalse(result);
        }
    }

    /**
     * プレイヤー登録時にCriticalExceptionが発生する場合
     */
    @Test
    void testInsertPlayer_CriticalException() throws Exception {
        try (
            var dbMock = mockStatic(DatabaseProvider.class);
            var errorMock = mockStatic(ErrorHandler.class);
            var mainMock = mockStatic(Main.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenThrow(new CriticalException("DB fail"));
            mainMock.when(Main::getInstance).thenReturn(mock(Main.class));

            boolean result = PlayerRoleDao.insertPlayer(uuid, "X", 1);
            assertFalse(result);
            errorMock.verify(() -> ErrorHandler.handleCriticalError(any(), eq("DB fail"), any()), times(1));
        }
    }

    /**
     * UUID指定でプレイヤー削除に成功する場合
     */
    @Test
    void testDeletePlayerByUUID_Success() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeUpdate()).thenReturn(1);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            boolean result = PlayerRoleDao.deletePlayerByUUID(uuid);
            assertTrue(result);
        }
    }

    /**
     * UUID指定でプレイヤー削除に失敗する場合
     */
    @Test
    void testDeletePlayerByUUID_Failure() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeUpdate()).thenReturn(0);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            boolean result = PlayerRoleDao.deletePlayerByUUID(uuid);
            assertFalse(result);
        }
    }

    /**
     * プレイヤー削除時にSQLExceptionが発生する場合
     */
    @Test
    void testDeletePlayerByUUID_SQLException() throws Exception {
        UUID uuid = UUID.randomUUID();
        Connection mockConn = mock(Connection.class);

        try (
            var dbMock = mockStatic(DatabaseProvider.class);
            var errorHandlerMock = mockStatic(ErrorHandler.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(mockConn);
            when(mockConn.prepareStatement(any())).thenThrow(new SQLException("Delete error"));
            errorHandlerMock.when(() -> ErrorHandler.handleCriticalError(any(), any(), any())).thenAnswer(_ -> null);

            boolean result = PlayerRoleDao.deletePlayerByUUID(uuid);
            assertFalse(result);
        }
    }

    /**
     * プレイヤー削除時にCriticalExceptionが発生する場合
     */
    @Test
    void testDeletePlayerByUUID_CriticalException() throws Exception {
        UUID uuid = UUID.randomUUID();

        try (var dbMock = mockStatic(DatabaseProvider.class);
            var errorMock = mockStatic(ErrorHandler.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenThrow(new CriticalException("error"));
            errorMock.when(() -> ErrorHandler.handleCriticalError(any(), anyString(), any())).thenAnswer(_ -> null);

            assertFalse(PlayerRoleDao.deletePlayerByUUID(uuid));
        }
    }

    /**
     * プレイヤーのロール更新に成功する場合
     */
    @Test
    void testUpdatePlayerRoleByUUID_Success() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeUpdate()).thenReturn(1);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            boolean result = PlayerRoleDao.updatePlayerRoleByUUID(uuid, 4);
            assertTrue(result);
        }
    }

    /**
     * プレイヤーのロール更新に失敗する場合
     */
    @Test
    void testUpdatePlayerRoleByUUID_Failure() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeUpdate()).thenReturn(0);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            boolean result = PlayerRoleDao.updatePlayerRoleByUUID(uuid, 4);
            assertFalse(result);
        }
    }

    /**
     * プレイヤーのロール更新時にSQLExceptionが発生する場合
     */
    @Test
    void testUpdatePlayerRoleByUUID_SQLException() throws Exception {
        try (
            var dbMock = mockStatic(DatabaseProvider.class);
            var logMock = mockStatic(LogWriter.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            when(conn.prepareStatement(any())).thenThrow(new SQLException("update failed"));

            logMock.when(() -> LogWriter.writeError(anyString(), any())).thenAnswer(_ -> null);

            boolean result = PlayerRoleDao.updatePlayerRoleByUUID(uuid, 4);
            assertFalse(result);
            logMock.verify(() -> LogWriter.writeError(contains("プレイヤー情報の更新に失敗"), any()), times(1));
        }
    }

    /**
     * プレイヤーのロール更新時にCriticalExceptionが発生する場合
     */
    @Test
    void testUpdatePlayerRoleByUUID_CriticalException() throws Exception {
        try (
            var dbMock = mockStatic(DatabaseProvider.class);
            var errorMock = mockStatic(ErrorHandler.class);
            var mainMock = mockStatic(Main.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenThrow(new CriticalException("critical update error"));
            mainMock.when(Main::getInstance).thenReturn(mock(Main.class));
            errorMock.when(() -> ErrorHandler.handleCriticalError(any(), anyString(), any())).thenAnswer(_ -> null);

            boolean result = PlayerRoleDao.updatePlayerRoleByUUID(uuid, 4);
            assertFalse(result);
            errorMock.verify(() -> ErrorHandler.handleCriticalError(any(), eq("critical update error"), any()),
                times(1));
        }
    }

    /**
     * 指定ロール検証時に該当ロールが存在する場合
     */
    @Test
    void testIsValidRole_ReturnsTrue() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(true);
        when(rs.getInt(1)).thenReturn(1);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            boolean result = PlayerRoleDao.isValidRole(2);
            assertTrue(result);
            verify(rs).close();
            verify(stmt).close();
            verify(conn).close();
        }
    }

    /**
     * 指定ロール検証時に該当ロールが存在しない場合
     */
    @Test
    void testIsValidRole_ReturnsFalse() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(true);
        when(rs.getInt(1)).thenReturn(0);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            boolean result = PlayerRoleDao.isValidRole(99);
            assertFalse(result);
        }
    }

    /**
     * 指定ロール検証時にResultSetが空の場合
     */
    @Test
    void testIsValidRole_ResultSetEmpty() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(false);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            boolean result = PlayerRoleDao.isValidRole(100);
            assertFalse(result);
        }
    }

    /**
     * 指定ロール検証時にSQLExceptionが発生する場合
     */
    @Test
    void testIsValidRole_SQLExceptionThrown() throws Exception {
        try (
            var dbMock = mockStatic(DatabaseProvider.class);
            var logMock = mockStatic(LogWriter.class)) {
            dbMock.when(DatabaseProvider::getConnection)
                .thenThrow(new SQLException("simulate"));

            logMock.when(() -> LogWriter.writeError(anyString(), any()))
                .thenAnswer(_ -> null);

            boolean result = PlayerRoleDao.isValidRole(1);
            assertFalse(result);
            logMock.verify(() -> LogWriter.writeError(contains("ロール存在チェックに失敗"), any()), times(1));
        }
    }

    /**
     * 指定ロール検証時にSQLExceptionが発生する場合
     */
    @Test
    void testIsValidRole_SQLException() throws Exception {
        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            Connection mockConn = mock(Connection.class);
            dbMock.when(DatabaseProvider::getConnection).thenReturn(mockConn);
            when(mockConn.prepareStatement(any())).thenThrow(new SQLException("Simulated error"));

            boolean result = PlayerRoleDao.isValidRole(1);
            assertFalse(result);
        }
    }

    /**
     * 指定ロール検証時にCriticalExceptionが発生する場合（パターン①）
     */
    @Test
    void testIsValidRole_CriticalExceptionThrown() throws Exception {
        try (
            var dbMock = mockStatic(DatabaseProvider.class);
            var errMock = mockStatic(ErrorHandler.class);
            var mainMock = mockStatic(Main.class)) {
            dbMock.when(DatabaseProvider::getConnection)
                .thenThrow(new CriticalException("critical"));

            Main dummyMain = mock(Main.class);
            mainMock.when(Main::getInstance).thenReturn(dummyMain);
            errMock.when(() -> ErrorHandler.handleCriticalError(any(), anyString(), any()))
                .thenAnswer(_ -> null);

            boolean result = PlayerRoleDao.isValidRole(1);
            assertFalse(result);
            errMock.verify(() -> ErrorHandler.handleCriticalError(any(), anyString(), any()), times(1));
        }
    }

    /**
     * 指定ロール検証時にCriticalExceptionが発生する場合（パターン②）
     */
    @Test
    void testIsValidRole_CriticalException() throws Exception {
        try (
            var dbMock = mockStatic(DatabaseProvider.class);
            var errorMock = mockStatic(ErrorHandler.class)) {

            dbMock.when(DatabaseProvider::getConnection)
                .thenThrow(new CriticalException("Critical error"));
            errorMock.when(() -> ErrorHandler.handleCriticalError(any(), anyString(), any()))
                .thenAnswer(_ -> null);

            boolean result = PlayerRoleDao.isValidRole(5);
            assertFalse(result);
        }
    }

    /**
     * ロールIDからRoleDataが取得できる場合
     */
    @Test
    void testFindRoleByRoleId_ReturnsRoleData() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(true);
        when(rs.getInt("id")).thenReturn(10);
        when(rs.getString("role_details")).thenReturn("特別な権限");
        when(rs.getString("login_text")).thenReturn("ようこそ %s");
        when(rs.getString("logout_text")).thenReturn("さようなら %s");
        when(rs.getString("kick_text")).thenReturn("%s がキックされました");
        when(rs.getString("ban_text")).thenReturn("%s がBANされました");
        when(rs.getTimestamp("update_time")).thenReturn(new Timestamp(System.currentTimeMillis()));

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            RoleData role = PlayerRoleDao.findRoleByRoleId(99);
            assertNotNull(role);
            assertEquals("特別な権限", role.getRoleDetails());
            verify(rs).close();
            verify(stmt).close();
            verify(conn).close();
        }
    }

    /**
     * ロールIDからRoleDataが見つからない場合
     */
    @Test
    void testFindRoleByRoleId_NotFound() throws Exception {
        Connection conn = mock(Connection.class);
        PreparedStatement stmt = mock(PreparedStatement.class);
        ResultSet rs = mock(ResultSet.class);

        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(false);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            assertNull(PlayerRoleDao.findRoleByRoleId(1));
            verify(rs).close();
            verify(stmt).close();
            verify(conn).close();
        }
    }

    /**
     * ロール検索時にSQLExceptionが発生する場合
     */
    @Test
    void testFindRoleByRoleId_SQLException() throws Exception {
        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            Connection mockConn = mock(Connection.class);
            dbMock.when(DatabaseProvider::getConnection).thenReturn(mockConn);
            when(mockConn.prepareStatement(any())).thenThrow(new SQLException("Simulated error"));

            assertNull(PlayerRoleDao.findRoleByRoleId(1));
        }
    }

    /**
     * ロール検索時にCriticalExceptionが発生する場合
     */
    @Test
    void testFindRoleByRoleId_CriticalException() throws Exception {
        try (var dbMock = mockStatic(DatabaseProvider.class);
            var errorMock = mockStatic(ErrorHandler.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenThrow(new CriticalException("error"));
            errorMock.when(() -> ErrorHandler.handleCriticalError(any(), anyString(), any())).thenAnswer(_ -> null);

            assertNull(PlayerRoleDao.findRoleByRoleId(1));
        }
    }

    /**
     * 全プレイヤー取得に成功する場合
     */
    @Test
    void testGetAllPlayers_ReturnsList() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(true, false);
        when(rs.getInt("id")).thenReturn(1);
        when(rs.getString("player_name")).thenReturn("P1");
        when(rs.getInt("role")).thenReturn(1);
        when(rs.getString("uuid")).thenReturn(uuid.toString());
        when(rs.getTimestamp("update_time")).thenReturn(new Timestamp(System.currentTimeMillis()));

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            List<PlayerData> players = PlayerRoleDao.getAllPlayers();
            assertEquals(1, players.size());
        }
    }

    /**
     * 全プレイヤー取得時にSQLExceptionが発生する場合
     */
    @Test
    void testGetAllPlayers_SQLException() throws Exception {
        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            Connection mockConn = mock(Connection.class);
            dbMock.when(DatabaseProvider::getConnection).thenReturn(mockConn);
            when(mockConn.prepareStatement(any())).thenThrow(new SQLException("Simulated error"));

            List<PlayerData> result = PlayerRoleDao.getAllPlayers();
            assertNotNull(result);
            assertTrue(result.isEmpty());
        }
    }

    /**
     * 全プレイヤー取得時にCriticalExceptionが発生する場合
     */
    @Test
    void testGetAllPlayers_CriticalException() throws Exception {
        try (var dbMock = mockStatic(DatabaseProvider.class);
            var errorMock = mockStatic(ErrorHandler.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenThrow(new CriticalException("error"));
            errorMock.when(() -> ErrorHandler.handleCriticalError(any(), anyString(), any())).thenAnswer(_ -> null);

            List<PlayerData> result = PlayerRoleDao.getAllPlayers();
            assertNotNull(result);
            assertTrue(result.isEmpty());
        }
    }

    /**
     * 非アクティブプレイヤー削除に成功する場合
     */
    @Test
    void testDeleteInactivePlayers_ReturnsCount() throws Exception {
        when(conn.prepareStatement(any())).thenReturn(stmt);
        when(stmt.executeUpdate()).thenReturn(2);

        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenReturn(conn);
            int result = PlayerRoleDao.deleteInactivePlayers(30);
            assertEquals(2, result);
        }
    }

    /**
     * 非アクティブプレイヤー削除時にSQLExceptionが発生する場合
     */
    @Test
    void testDeleteInactivePlayers_SQLException() throws Exception {
        try (var dbMock = mockStatic(DatabaseProvider.class)) {
            Connection mockConn = mock(Connection.class);
            dbMock.when(DatabaseProvider::getConnection).thenReturn(mockConn);
            when(mockConn.prepareStatement(any())).thenThrow(new SQLException("Simulated error"));

            int result = PlayerRoleDao.deleteInactivePlayers(30);
            assertEquals(0, result);
        }
    }

    /**
     * 非アクティブプレイヤー削除時にCriticalExceptionが発生する場合
     */
    @Test
    void testDeleteInactivePlayers_CriticalException() throws Exception {
        try (var dbMock = mockStatic(DatabaseProvider.class);
            var errorMock = mockStatic(ErrorHandler.class)) {
            dbMock.when(DatabaseProvider::getConnection).thenThrow(new CriticalException("error"));
            errorMock.when(() -> ErrorHandler.handleCriticalError(any(), anyString(), any())).thenAnswer(_ -> null);

            int deleted = PlayerRoleDao.deleteInactivePlayers(30);
            assertEquals(0, deleted);
        }
    }

    /**
     * 活動更新が名前と時刻だけを変え、roleを束縛せず接続を閉じることの確認
     */
    @Test
    void testTouchPlayerActivitySuccessPreservesRole() throws Exception {
        when(conn.prepareStatement(contains("SET player_name = ?, update_time = ?"))).thenReturn(stmt);
        when(stmt.executeUpdate()).thenReturn(1);
        try (var db = mockStatic(DatabaseProvider.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            assertTrue(PlayerRoleDao.touchPlayerActivity(uuid, "CurrentName"));
            verify(stmt).setString(1, "CurrentName");
            verify(stmt).setString(3, uuid.toString());
            verify(stmt, never()).setInt(anyInt(), anyInt());
            verify(stmt).close();
            verify(conn).close();
        }
    }

    /**
     * 活動更新の対象が0件なら成功扱いにしないことの確認
     */
    @Test
    void testTouchPlayerActivityReturnsFalseWhenNoRowUpdated() throws Exception {
        when(conn.prepareStatement(anyString())).thenReturn(stmt);
        when(stmt.executeUpdate()).thenReturn(0);
        try (var db = mockStatic(DatabaseProvider.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            assertFalse(PlayerRoleDao.touchPlayerActivity(uuid, "CurrentName"));
        }
    }

    /**
     * 活動更新の文を作れない場合にfalseとログを返し、接続を閉じることの確認
     */
    @Test
    void testTouchPlayerActivitySqlException() throws Exception {
        when(conn.prepareStatement(anyString())).thenThrow(new SQLException("touch"));
        try (var db = mockStatic(DatabaseProvider.class);
            var logWriter = mockStatic(LogWriter.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            assertFalse(PlayerRoleDao.touchPlayerActivity(uuid, "CurrentName"));
            logWriter.verify(() -> LogWriter.writeError(contains("activity"), any(SQLException.class)));
            verify(conn).close();
        }
    }

    /**
     * 活動更新の接続設定が不正なら重大障害の処理へ渡すことの確認
     */
    @Test
    void testTouchPlayerActivityCriticalException() {
        try (var db = mockStatic(DatabaseProvider.class);
            var errors = mockStatic(ErrorHandler.class)) {
            db.when(DatabaseProvider::getConnection).thenThrow(new CriticalException("touch"));
            assertFalse(PlayerRoleDao.touchPlayerActivity(uuid, "CurrentName"));
            errors.verify(() -> ErrorHandler.handleCriticalError(any(), contains("touch"), any()));
        }
    }

    /**
     * プレイヤー未登録時に各closeが失敗しても、全リソースの解放を試すことの確認
     */
    @Test
    void testFindPlayerClosesAllResourcesWhenCloseThrows() throws Exception {
        when(conn.prepareStatement(anyString())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(false);
        doThrow(new SQLException("rs close")).when(rs).close();
        doThrow(new SQLException("stmt close")).when(stmt).close();
        doThrow(new SQLException("conn close")).when(conn).close();
        try (var db = mockStatic(DatabaseProvider.class);
            var _ = mockStatic(LogWriter.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            assertNull(PlayerRoleDao.findPlayerByUUID(uuid));
            verify(rs).close();
            verify(stmt).close();
            verify(conn).close();
        }
    }

    /**
     * role未登録時に各closeが失敗しても、全リソースの解放を試すことの確認
     */
    @Test
    void testFindRoleClosesAllResourcesWhenCloseThrows() throws Exception {
        when(conn.prepareStatement(anyString())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(false);
        doThrow(new SQLException("rs close")).when(rs).close();
        doThrow(new SQLException("stmt close")).when(stmt).close();
        doThrow(new SQLException("conn close")).when(conn).close();
        try (var db = mockStatic(DatabaseProvider.class);
            var _ = mockStatic(LogWriter.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            assertNull(PlayerRoleDao.findRoleByRoleId(1));
            verify(rs).close();
            verify(stmt).close();
            verify(conn).close();
        }
    }

    /**
     * プレイヤーを読み出せても解放に失敗したら、通常の検索入口はnullへ変換することの確認
     */
    @Test
    void testFindPlayerReturnPathClosesAllResourcesWhenCloseThrows() throws Exception {
        when(conn.prepareStatement(anyString())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(true);
        when(rs.getString("player_name")).thenReturn("name");
        when(rs.getTimestamp("update_time")).thenReturn(new Timestamp(1));
        doThrow(new SQLException("rs close")).when(rs).close();
        doThrow(new SQLException("stmt close")).when(stmt).close();
        doThrow(new SQLException("conn close")).when(conn).close();
        try (var db = mockStatic(DatabaseProvider.class);
            var _ = mockStatic(LogWriter.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            assertNull(PlayerRoleDao.findPlayerByUUID(uuid));
        }
    }

    /**
     * roleを読み出せても解放に失敗したら、通常の検索入口はnullへ変換することの確認
     */
    @Test
    void testFindRoleReturnPathClosesAllResourcesWhenCloseThrows() throws Exception {
        when(conn.prepareStatement(anyString())).thenReturn(stmt);
        when(stmt.executeQuery()).thenReturn(rs);
        when(rs.next()).thenReturn(true);
        when(rs.getTimestamp("update_time")).thenReturn(new Timestamp(1));
        doThrow(new SQLException("rs close")).when(rs).close();
        doThrow(new SQLException("stmt close")).when(stmt).close();
        doThrow(new SQLException("conn close")).when(conn).close();
        try (var db = mockStatic(DatabaseProvider.class);
            var _ = mockStatic(LogWriter.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            assertNull(PlayerRoleDao.findRoleByRoleId(1));
        }
    }

    /**
     * 接続・文・結果が個別にnullの異常時に、プレイヤー検索が例外を返す経路の確認
     */
    @Test
    void testFindPlayerNullJdbcResourcesExerciseCloseGuards() throws Exception {
        try (var db = mockStatic(DatabaseProvider.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(null);
            assertThrows(NullPointerException.class, () -> PlayerRoleDao.findPlayerByUUID(uuid));
        }
        try (var db = mockStatic(DatabaseProvider.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            when(conn.prepareStatement(anyString())).thenReturn(null);
            assertThrows(NullPointerException.class, () -> PlayerRoleDao.findPlayerByUUID(uuid));
        }
        try (var db = mockStatic(DatabaseProvider.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            when(conn.prepareStatement(anyString())).thenReturn(stmt);
            when(stmt.executeQuery()).thenReturn(null);
            assertThrows(NullPointerException.class, () -> PlayerRoleDao.findPlayerByUUID(uuid));
        }
    }

    /**
     * 接続・文・結果が個別にnullの異常時に、role検索が例外を返す経路の確認
     */
    @Test
    void testFindRoleNullJdbcResourcesExerciseCloseGuards() throws Exception {
        try (var db = mockStatic(DatabaseProvider.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(null);
            assertThrows(NullPointerException.class, () -> PlayerRoleDao.findRoleByRoleId(1));
        }
        try (var db = mockStatic(DatabaseProvider.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            when(conn.prepareStatement(anyString())).thenReturn(null);
            assertThrows(NullPointerException.class, () -> PlayerRoleDao.findRoleByRoleId(1));
        }
        try (var db = mockStatic(DatabaseProvider.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            when(conn.prepareStatement(anyString())).thenReturn(stmt);
            when(stmt.executeQuery()).thenReturn(null);
            assertThrows(NullPointerException.class, () -> PlayerRoleDao.findRoleByRoleId(1));
        }
    }

    /**
     * 文の作成・検索実行でSQL例外が発生した場合の、プレイヤー検索の失敗処理の確認
     */
    @Test
    void testFindPlayerSqlExceptionsDuringResourceAcquisition() throws Exception {
        try (var db = mockStatic(DatabaseProvider.class);
            var _ = mockStatic(LogWriter.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            when(conn.prepareStatement(anyString())).thenThrow(new SQLException("prepare"));
            assertNull(PlayerRoleDao.findPlayerByUUID(uuid));
        }
        reset(conn, stmt);
        try (var db = mockStatic(DatabaseProvider.class);
            var _ = mockStatic(LogWriter.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            when(conn.prepareStatement(anyString())).thenReturn(stmt);
            when(stmt.executeQuery()).thenThrow(new SQLException("query"));
            assertNull(PlayerRoleDao.findPlayerByUUID(uuid));
        }
    }

    /**
     * 文の作成・検索実行でSQL例外が発生した場合の、role検索の失敗処理の確認
     */
    @Test
    void testFindRoleSqlExceptionsDuringResourceAcquisition() throws Exception {
        try (var db = mockStatic(DatabaseProvider.class);
            var _ = mockStatic(LogWriter.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            when(conn.prepareStatement(anyString())).thenThrow(new SQLException("prepare"));
            assertNull(PlayerRoleDao.findRoleByRoleId(1));
        }
        reset(conn, stmt);
        try (var db = mockStatic(DatabaseProvider.class);
            var _ = mockStatic(LogWriter.class)) {
            db.when(DatabaseProvider::getConnection).thenReturn(conn);
            when(conn.prepareStatement(anyString())).thenReturn(stmt);
            when(stmt.executeQuery()).thenThrow(new SQLException("query"));
            assertNull(PlayerRoleDao.findRoleByRoleId(1));
        }
    }

    /**
     * 結果・文・接続の各解放が失敗した場合の、プレイヤー検索結果のnullへの変換の確認
     */
    @Test
    void testFindPlayerEachCloseFailurePath() throws Exception {
        for (int resource = 0; resource < 3; resource++) {
            reset(conn, stmt, rs);
            when(conn.prepareStatement(anyString())).thenReturn(stmt);
            when(stmt.executeQuery()).thenReturn(rs);
            when(rs.next()).thenReturn(false);
            if (resource == 0)
                doThrow(new SQLException("rs")).when(rs).close();
            if (resource == 1)
                doThrow(new SQLException("stmt")).when(stmt).close();
            if (resource == 2)
                doThrow(new SQLException("conn")).when(conn).close();
            try (var db = mockStatic(DatabaseProvider.class);
                var _ = mockStatic(LogWriter.class)) {
                db.when(DatabaseProvider::getConnection).thenReturn(conn);
                assertNull(PlayerRoleDao.findPlayerByUUID(uuid));
            }
        }
    }

    /**
     * 結果・文・接続の各解放が失敗した場合の、role検索結果のnullへの変換の確認
     */
    @Test
    void testFindRoleEachCloseFailurePath() throws Exception {
        for (int resource = 0; resource < 3; resource++) {
            reset(conn, stmt, rs);
            when(conn.prepareStatement(anyString())).thenReturn(stmt);
            when(stmt.executeQuery()).thenReturn(rs);
            when(rs.next()).thenReturn(false);
            if (resource == 0)
                doThrow(new SQLException("rs")).when(rs).close();
            if (resource == 1)
                doThrow(new SQLException("stmt")).when(stmt).close();
            if (resource == 2)
                doThrow(new SQLException("conn")).when(conn).close();
            try (var db = mockStatic(DatabaseProvider.class);
                var _ = mockStatic(LogWriter.class)) {
                db.when(DatabaseProvider::getConnection).thenReturn(conn);
                assertNull(PlayerRoleDao.findRoleByRoleId(1));
            }
        }
    }

    /**
     * プレイヤー検索本体の障害に各解放障害を重ねても、通常の入口がnullを返すことの確認
     */
    @Test
    void testFindPlayerSuppressedCloseFailurePaths() throws Exception {
        for (int resource = 0; resource < 3; resource++) {
            reset(conn, stmt, rs);
            when(conn.prepareStatement(anyString())).thenReturn(stmt);
            when(stmt.executeQuery()).thenReturn(rs);
            when(rs.next()).thenThrow(new SQLException("query body"));
            if (resource == 0)
                doThrow(new SQLException("rs")).when(rs).close();
            if (resource == 1)
                doThrow(new SQLException("stmt")).when(stmt).close();
            if (resource == 2)
                doThrow(new SQLException("conn")).when(conn).close();
            try (var db = mockStatic(DatabaseProvider.class);
                var _ = mockStatic(LogWriter.class)) {
                db.when(DatabaseProvider::getConnection).thenReturn(conn);
                assertNull(PlayerRoleDao.findPlayerByUUID(uuid));
            }
        }
    }

    /**
     * role検索本体の障害に各解放障害を重ねても、通常の入口がnullを返すことの確認
     */
    @Test
    void testFindRoleSuppressedCloseFailurePaths() throws Exception {
        for (int resource = 0; resource < 3; resource++) {
            reset(conn, stmt, rs);
            when(conn.prepareStatement(anyString())).thenReturn(stmt);
            when(stmt.executeQuery()).thenReturn(rs);
            when(rs.next()).thenThrow(new SQLException("query body"));
            if (resource == 0)
                doThrow(new SQLException("rs")).when(rs).close();
            if (resource == 1)
                doThrow(new SQLException("stmt")).when(stmt).close();
            if (resource == 2)
                doThrow(new SQLException("conn")).when(conn).close();
            try (var db = mockStatic(DatabaseProvider.class);
                var _ = mockStatic(LogWriter.class)) {
                db.when(DatabaseProvider::getConnection).thenReturn(conn);
                assertNull(PlayerRoleDao.findRoleByRoleId(1));
            }
        }
    }
}
