/*
######################################################################################################################################################
# ファイル   : ConfirmationClient.java
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
import com.google.gson.Gson;
import com.google.gson.JsonObject;
import io.netty.buffer.ByteBuf;
import io.netty.buffer.Unpooled;
import java.io.InputStreamReader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;
import net.kyori.adventure.key.Key;
import net.kyori.adventure.text.Component;
import net.kyori.adventure.text.TextComponent;
import org.geysermc.mcprotocollib.auth.GameProfile;
import org.geysermc.mcprotocollib.auth.SessionService;
import org.geysermc.mcprotocollib.network.Session;
import org.geysermc.mcprotocollib.network.event.session.SessionAdapter;
import org.geysermc.mcprotocollib.network.factory.ClientNetworkSessionFactory;
import org.geysermc.mcprotocollib.network.packet.Packet;
import org.geysermc.mcprotocollib.protocol.MinecraftConstants;
import org.geysermc.mcprotocollib.protocol.MinecraftProtocol;
import org.geysermc.mcprotocollib.protocol.codec.MinecraftCodec;
import org.geysermc.mcprotocollib.protocol.codec.MinecraftTypes;
import org.geysermc.mcprotocollib.protocol.data.game.entity.player.PlayerSpawnInfo;
import org.geysermc.mcprotocollib.protocol.data.game.entity.player.GameMode;
import org.geysermc.mcprotocollib.protocol.data.game.entity.player.PositionElement;
import org.geysermc.mcprotocollib.protocol.packet.common.clientbound.ClientboundDisconnectPacket;
import org.geysermc.mcprotocollib.protocol.packet.ingame.clientbound.level.ClientboundGameEventPacket;
import org.geysermc.mcprotocollib.protocol.packet.ingame.clientbound.ClientboundLoginPacket;
import org.geysermc.mcprotocollib.protocol.packet.ingame.clientbound.ClientboundRespawnPacket;
import org.geysermc.mcprotocollib.protocol.packet.ingame.clientbound.ClientboundSystemChatPacket;
import org.geysermc.mcprotocollib.protocol.packet.ingame.clientbound.entity.player.ClientboundPlayerPositionPacket;
import org.geysermc.mcprotocollib.protocol.packet.ingame.serverbound.ServerboundChatCommandPacket;
import org.geysermc.mcprotocollib.protocol.packet.ingame.serverbound.level.ServerboundAcceptTeleportationPacket;
import org.geysermc.mcprotocollib.protocol.packet.login.clientbound.ClientboundLoginDisconnectPacket;

/**
 * 固定したJava版の接続と、宛先を変えない操作の確認
 */
public final class ConfirmationClient {
    private static final Gson JSON = new Gson();
    private static final Path STATE = Path.of("/work/client-state.json");
    private static final Path REQUEST = Path.of("/work/client-command.json");
    private final AtomicInteger spawns = new AtomicInteger();
    private final AtomicInteger positions = new AtomicInteger();
    private final List<String> markers = new CopyOnWriteArrayList<>();
    private volatile int mode = -1;
    private volatile String world = "";
    private volatile boolean refused;
    private double x;
    private double y;
    private double z;
    private float yaw;
    private float pitch;

    /**
     * 通常の4モードと、以前のモード5通りの読出し位置の照合
     */
    static void decoderCheck() {
        if (MinecraftCodec.CODEC.getProtocolVersion() != 777) {
            throw new IllegalStateException("codec");
        }
        for (int current = 0; current < 4; current++) {
            for (int previous = 0; previous < 5; previous++) {
                ByteBuf input = Unpooled.buffer();
                try {
                    MinecraftTypes.writeVarInt(input, 2);
                    MinecraftTypes.writeResourceLocation(input, Key.key("minecraft:world"));
                    input.writeLong(7);
                    MinecraftTypes.writeVarInt(input, current);
                    MinecraftTypes.writeVarInt(input, previous);
                    input.writeBoolean(false);
                    input.writeBoolean(true);
                    input.writeBoolean(false);
                    MinecraftTypes.writeVarInt(input, 31);
                    MinecraftTypes.writeVarInt(input, 63);
                    input.writeInt(0x12345678);
                    PlayerSpawnInfo value = MinecraftTypes.readPlayerSpawnInfo(input);
                    // 固定版の既知の誤読箇所は参照しない。現在値と後続の全項目を照合する。
                    if (value.getDimension() != 2 || value.getGameMode().ordinal() != current
                        || !value.getWorldName().equals(Key.key("minecraft:world")) || value.getHashedSeed() != 7
                        || value.isDebug() || !value.isFlat() || value.getLastDeathPos() != null
                        || value.getPortalCooldown() != 31 || value.getSeaLevel() != 63
                        || input.readInt() != 0x12345678 || input.isReadable()) {
                        throw new IllegalStateException("spawn decoder");
                    }
                } finally {
                    input.release();
                }
            }
        }
    }

    /**
     * 受信した画面文言の文字列化
     *
     * @param value 受信した文言
     * @return 装飾を除く文字列
     */
    private static String plain(Component value) {
        StringBuilder text = new StringBuilder(value instanceof TextComponent part ? part.content() : "");
        for (Component child : value.children()) {
            text.append(plain(child));
        }
        return text.toString();
    }

    /**
     * 失敗を合格にせず、観測した件数だけを一時ファイルへ保存
     *
     * @param alive 接続中か
     * @param step 完了した操作番号
     * @throws Exception 保存失敗
     */
    private void save(boolean alive, int step) throws Exception {
        Path temporary = Path.of("/work/client-state.tmp");
        Files.writeString(temporary, JSON.toJson(Map.of("alive", alive, "step", step, "spawns", spawns.get(), "positions", positions.get(), "mode", mode, "world", world, "markers", new ArrayList<>(markers), "refused", refused)));
        Files.move(temporary, STATE, java.nio.file.StandardCopyOption.REPLACE_EXISTING, java.nio.file.StandardCopyOption.ATOMIC_MOVE);
    }

    /**
     * 入場、移動、明示的な認証拒否の観測
     *
     * @param request 接続先と試験用の名前
     * @throws Exception 接続または記録失敗
     */
    private void run(JsonObject request) throws Exception {
        String name = request.get("name").getAsString();
        if (!name.matches("test_[A-Za-z0-9]{1,11}")) {
            throw new IllegalArgumentException("name");
        }
        boolean negative = request.get("negative").getAsBoolean();
        String watch = request.has("watch") ? request.get("watch").getAsString() : name;
        if (!watch.matches("test_[A-Za-z0-9]{1,11}")) {
            throw new IllegalArgumentException("watch");
        }
        MinecraftProtocol protocol = new MinecraftProtocol(name);
        var session = ClientNetworkSessionFactory.factory().setAddress(request.get("host").getAsString(), 25565).setProtocol(protocol).create();
        session.setFlag(MinecraftConstants.FOLLOW_TRANSFERS, false);
        if (negative) {
            session.setFlag(MinecraftConstants.PROFILE_KEY, new GameProfile(UUID.randomUUID(), name));
            session.setFlag(MinecraftConstants.ACCESS_TOKEN_KEY, "test-unregistered");
            session.setFlag(MinecraftConstants.SESSION_SERVICE_KEY, new SessionService() {
                /**
                 * 正規サービスへの登録を行わない未認証の接続
                 *
                 * @param profile 試験用の識別子
                 * @param token ダミー値
                 * @param serverId 接続の識別子
                 */
                @Override
                public void joinServer(GameProfile profile, String token, String serverId) {
                }
            });
        }
        session.addListener(new SessionAdapter() {
            /**
             * 受信した位置と合図だけの記録
             *
             * @param connection 接続
             * @param packet 受信した情報
             */
            @Override
            public void packetReceived(Session connection, Packet packet) {
                PlayerSpawnInfo spawn = packet instanceof ClientboundLoginPacket login ? login.getCommonPlayerSpawnInfo() : packet instanceof ClientboundRespawnPacket respawn ? respawn.getCommonPlayerSpawnInfo() : null;
                if (spawn != null) {
                    spawns.incrementAndGet();
                    mode = spawn.getGameMode().ordinal();
                    world = spawn.getWorldName().asString();
                }
                if (packet instanceof ClientboundGameEventPacket change && change.getValue() instanceof GameMode current) {
                    mode = current.ordinal();
                }
                if (packet instanceof ClientboundPlayerPositionPacket position) {
                    x = position.getPosition().getX() + (position.getRelatives().contains(PositionElement.X) ? x : 0);
                    y = position.getPosition().getY() + (position.getRelatives().contains(PositionElement.Y) ? y : 0);
                    z = position.getPosition().getZ() + (position.getRelatives().contains(PositionElement.Z) ? z : 0);
                    yaw = position.getYRot() + (position.getRelatives().contains(PositionElement.Y_ROT) ? yaw : 0);
                    pitch = position.getXRot() + (position.getRelatives().contains(PositionElement.X_ROT) ? pitch : 0);
                    connection.send(new ServerboundAcceptTeleportationPacket(position.getId(), x, y, z, yaw, pitch));
                    positions.incrementAndGet();
                }
                if (packet instanceof ClientboundSystemChatPacket chat) {
                    String text = plain(chat.getContent());
                    if (text.matches("test-[a-z0-9-]{1,80}")) {
                        markers.add(text);
                    }
                    if (text.contains(watch) && text.contains("ログインしました")) {
                        markers.add("greeting-login");
                    }
                    if (text.contains(watch) && text.contains("ログアウトしました")) {
                        markers.add("greeting-logout");
                    }
                    String formatted = chat.getContent().toString().toLowerCase(java.util.Locale.ROOT);
                    if (formatted.contains("permission") || formatted.contains("unknown.command") || formatted.contains("command.unknown")) {
                        markers.add("permission-denied");
                    }
                }
                Component rejected = packet instanceof ClientboundLoginDisconnectPacket login ? login.getReason() : packet instanceof ClientboundDisconnectPacket common ? common.getReason() : null;
                if (rejected != null && rejected.toString().toLowerCase(java.util.Locale.ROOT).contains("whitelist")) {
                    markers.add("whitelist-denied");
                }
                if (packet instanceof ClientboundLoginDisconnectPacket rejection) {
                    String text = rejection.getReason().toString().toLowerCase(java.util.Locale.ROOT);
                    refused = text.contains("verify") || text.contains("authenticate") || text.contains("unverified") || text.contains("not authenticated");
                }
            }
        });
        int step = 0;
        try {
            session.connect(true);
            long deadline = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(900);
            while (System.nanoTime() < deadline) {
                if (Files.exists(REQUEST)) {
                    JsonObject operation = JSON.fromJson(Files.readString(REQUEST), JsonObject.class);
                    if (operation.get("step").getAsInt() > step) {
                        String command = operation.get("command").getAsString();
                        if (!command.matches("server server[12]|gamemode (survival|creative|spectator)|execute in minecraft:(resource|resource_nether|resource_the_end|overworld) run tp @s 0 100 0")) {
                            throw new IllegalArgumentException("command");
                        }
                        session.send(new ServerboundChatCommandPacket(command));
                        step = operation.get("step").getAsInt();
                    }
                }
                save(session.isConnected(), step);
                if (!session.isConnected()) {
                    break;
                }
                Thread.sleep(100);
            }
        } finally {
            session.disconnect(Component.text("test complete"));
            save(false, step);
        }
    }

    /**
     * 接続前の照合と、秘密を出さない終了処理
     *
     * @param args 未使用
     */
    public static void main(String[] args) {
        int status = 1;
        try {
            decoderCheck();
            JsonObject request = JSON.fromJson(new InputStreamReader(System.in, java.nio.charset.StandardCharsets.UTF_8), JsonObject.class);
            if (!request.has("selftest")) {
                new ConfirmationClient().run(request);
            }
            status = 0;
        } catch (Exception error) {
            System.out.println("{\"status\":\"failed\"}");
        } finally {
            System.exit(status);
        }
    }
}
