package cn.riskplatform.media;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.RuntimeIdentity;
import cn.riskplatform.diagnostics.DebugBuffer;
import cn.riskplatform.gateway.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import java.io.IOException;
import java.net.*;
import java.nio.*;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.time.*;
import java.util.*;
import java.util.concurrent.*;

/** SPV1 App relay. UDP heartbeats renew viewing activity, never device/control/auth leases. */
public final class AppVideoRelay implements AutoCloseable {
    private record Grant(
            long deviceId,
            String code,
            long userId,
            long bindingId,
            String generation,
            String appSession,
            String token,
            long expiry,
            int width) {}

    private static final class Subscription {
        InetSocketAddress peer;
        String cid;
        long sid, lastSeen, authorizedUntil, lastSent, sequence;
        int fps, sendErrors;
        Grant grant;
    }

    private record Parsed(String cid, String code, String token, int fps) {}

    private record Rate(long start, int count) {}

    private final Object lock = new Object();
    private final Map<Long, Subscription> sessions = new HashMap<>();
    private final Map<InetSocketAddress, Long> peers = new HashMap<>();
    private final Set<InetSocketAddress> pending = new HashSet<>();
    private final LinkedHashMap<String, Rate> rates = new LinkedHashMap<>();
    private final Map<Long, Long> lastTrace = new HashMap<>();
    private final ExecutorService workers = Executors.newVirtualThreadPerTaskExecutor();
    private final ScheduledExecutorService timer =
            Executors.newScheduledThreadPool(
                    2, Thread.ofPlatform().daemon().name("app-video-", 0).factory());
    private final SecureRandom random = new SecureRandom();
    private final Database db;
    private final AuthenticationService auth;
    private final GatewayEngine gateway;
    private final GatewayStore store;
    private final RuntimeIdentity runtime;
    private final FrameStore frames;
    private final VideoTelemetry telemetry;
    private final Clock clock;
    private final DebugBuffer monitor;
    private volatile DatagramSocket socket;

    public AppVideoRelay(
            Database db,
            AuthenticationService auth,
            GatewayEngine gateway,
            GatewayStore store,
            RuntimeIdentity runtime,
            FrameStore frames,
            VideoTelemetry telemetry,
            Clock clock,
            DebugBuffer monitor) {
        this.db = db;
        this.auth = auth;
        this.gateway = gateway;
        this.store = store;
        this.runtime = runtime;
        this.frames = frames;
        this.telemetry = telemetry;
        this.clock = clock;
        this.monitor = monitor;
    }

    public void start(String host, int port) throws IOException {
        DatagramSocket listener = new DatagramSocket(null);
        listener.bind(new InetSocketAddress(host, port));
        socket = listener;
        telemetry.appPort = listener.getLocalPort();
        telemetry.appRunning = true;
        workers.execute(() -> receiveLoop(listener));
        timer.scheduleWithFixedDelay(this::pumpSafely, 0, 100, TimeUnit.MILLISECONDS);
        timer.scheduleWithFixedDelay(this::refreshSafely, 0, 1, TimeUnit.SECONDS);
    }

    private void receiveLoop(DatagramSocket listener) {
        byte[] bytes = new byte[4097];
        while (!listener.isClosed())
            try {
                DatagramPacket packet = new DatagramPacket(bytes, bytes.length);
                listener.receive(packet);
                if (packet.getLength() <= 4096)
                    receive(
                            Arrays.copyOf(packet.getData(), packet.getLength()),
                            (InetSocketAddress) packet.getSocketAddress());
            } catch (IOException failure) {
                if (listener.isClosed()) return;
            }
    }

    private void receive(byte[] bytes, InetSocketAddress peer) {
        long now = System.nanoTime();
        synchronized (lock) {
            String ip = peer.getAddress().getHostAddress();
            Rate old = rates.remove(ip);
            if (old == null || now - old.start >= 1_000_000_000L) old = new Rate(now, 0);
            if (old.count >= 32) {
                rates.put(ip, old);
                return;
            }
            rates.put(ip, new Rate(old.start, old.count + 1));
            while (rates.size() > 256) rates.remove(rates.keySet().iterator().next());
        }
        Map<String, Object> message;
        try {
            message = object(bytes);
            Validation.integer(message, "v", 1, 1);
        } catch (ApiException failure) {
            return;
        }
        String type = string(message, "t", "");
        if (Set.of("hb", "unsub").contains(type)) {
            long sid;
            try {
                sid = Validation.integer(message, "sid", 1, FirmwareProtocol.UINT32);
            } catch (ApiException failure) {
                return;
            }
            synchronized (lock) {
                Subscription session = sessions.get(sid);
                if (session == null || !peer.equals(session.peer)) return;
                if (type.equals("unsub")) remove(session, "unsubscribe");
                else session.lastSeen = now;
            }
            return;
        }
        if (!type.equals("sub")) {
            error(peer, null, new ApiException(400, "bad_request", "未知UDP控制报文"));
            return;
        }
        Parsed parsed;
        try {
            parsed = parseSubscription(message);
        } catch (ApiException failure) {
            error(
                    peer,
                    message.get("cid") instanceof String cid && cid.length() <= 64 ? cid : null,
                    failure);
            return;
        }
        synchronized (lock) {
            if (pending.contains(peer)) return;
            if (pending.size() >= 8) {
                error(peer, parsed.cid, new ApiException(503, "server_busy", "订阅请求繁忙，请稍后重试"));
                return;
            }
            pending.add(peer);
        }
        workers.execute(() -> subscribe(peer, parsed));
    }

    private Parsed parseSubscription(Map<String, Object> message) {
        String cid = Validation.text(message, "cid", 1, 64, false);
        if (!cid.matches("[A-Za-z0-9_-]+")) throw ApiException.invalid("cid格式无效");
        String target = Validation.text(message, "target", 1, 3500, false);
        if (target.codePoints().anyMatch(value -> value < 32))
            throw ApiException.invalid("target无效");
        URI uri;
        try {
            uri = URI.create(target);
        } catch (IllegalArgumentException failure) {
            throw ApiException.invalid("target无效");
        }
        if (uri.isAbsolute()
                || uri.getRawAuthority() != null
                || uri.getRawFragment() != null
                || !"/api/v1/device/video/stream".equals(uri.getRawPath()))
            throw new ApiException(404, "not_found", "UDP视频订阅接口不存在");
        Map<String, Object> query = map();
        String raw = uri.getRawQuery();
        if (raw == null) throw ApiException.invalid("缺少查询参数");
        String[] pairs = raw.split("&", -1);
        if (pairs.length > 10) throw ApiException.invalid("查询参数过多");
        try {
            for (String pair : pairs) {
                String[] fields = pair.split("=", 2);
                String key = URLDecoder.decode(fields[0], StandardCharsets.UTF_8),
                        value =
                                fields.length == 2
                                        ? URLDecoder.decode(fields[1], StandardCharsets.UTF_8)
                                        : "";
                if (!Set.of("device_code", "token", "fps", "w").contains(key)
                        || query.containsKey(key)) throw ApiException.invalid("查询参数重复或包含未知字段");
                query.put(key, value);
            }
        } catch (IllegalArgumentException failure) {
            throw ApiException.invalid("查询参数无效");
        }
        String code = Validation.text(query, "device_code", 1, 64, false),
                token = string(query, "token", "");
        if (!code.matches("[A-Za-z0-9_-]+")) throw ApiException.invalid("device_code无效");
        if (token.isEmpty()) throw new ApiException(401, "unauthorized", "需要App登录令牌");
        try {
            int fps = Integer.parseInt(string(query, "fps", "10")),
                    width = Integer.parseInt(string(query, "w", "0"));
            if (fps < 1 || fps > 10 || width < 0 || width > 4096) throw new NumberFormatException();
            return new Parsed(cid, code, token, fps);
        } catch (NumberFormatException failure) {
            throw ApiException.invalid("fps须为1到10，w须为0到4096的整数");
        }
    }

    private Grant authorize(String token, String code, Grant previous) {
        Principal user = auth.principal("Bearer " + token, true);
        Map<String, Object> device = gateway.owned(user, code, false, false);
        long id = number(device, "id", 0);
        Map<String, Object> binding =
                db.one(
                        "SELECT id FROM device_bindings WHERE device_id=? AND user_id=? AND"
                                + " binding_status='active'",
                        id,
                        user.id());
        if (binding == null) throw new ApiException(403, "forbidden", "设备已解除绑定");
        GatewayState state = store.find(id);
        if (state == null
                || !state.online(clock)
                || !runtime.serverSession().equals(state.serverSession)
                || !yes(state.status, "_cloud_session_ready"))
            throw new ApiException(503, "device_offline", "设备离线或尚未完成云端会话确认");
        if (!yes(state.status, "video_capable"))
            throw new ApiException(404, "not_found", "设备未声明摄像头能力");
        if (!yes(state.status, "camera_online"))
            throw new ApiException(503, "device_offline", "设备摄像头离线");
        if (previous != null) {
            if (number(binding, "id", 0) != previous.bindingId
                    || !frames.generation(id).equals(previous.generation))
                throw new ApiException(403, "forbidden", "设备归属或视频会话已变化，请重新订阅");
            if (!state.videoEnabled) throw new ApiException(503, "video_not_enabled", "视频预览已停止");
        } else if (!state.videoEnabled) gateway.video(user, code, true, false);
        FrameStore.Frame frame = frames.latest(id, true);
        return new Grant(
                id,
                code,
                user.id(),
                number(binding, "id", 0),
                frames.generation(id),
                user.sessionId(),
                token,
                user.expiresAt(),
                frame == null ? 0 : jpegWidth(frame.jpeg()));
    }

    private void subscribe(InetSocketAddress peer, Parsed parsed) {
        long checked = System.nanoTime();
        try {
            synchronized (lock) {
                capacity(peer);
            }
            Grant grant = authorize(parsed.token, parsed.code, null);
            synchronized (lock) {
                if (!telemetry.appRunning) return;
                if (System.nanoTime() - checked > 1_500_000_000L)
                    throw new ApiException(503, "server_busy", "视频鉴权超时，请重试");
                capacity(peer);
                Subscription old = sessions.get(peers.get(peer));
                if (old != null && old.cid.equals(parsed.cid)) {
                    if (old.grant.userId != grant.userId
                            || old.grant.deviceId != grant.deviceId
                            || old.grant.bindingId != grant.bindingId
                            || !old.grant.generation.equals(grant.generation)
                            || !Objects.equals(old.grant.appSession, grant.appSession))
                        throw ApiException.invalid("同一cid不能更换设备或身份，请使用新cid");
                    old.lastSeen = System.nanoTime();
                    old.grant = grant;
                    old.authorizedUntil = checked + 1_500_000_000L;
                    ack(old);
                    return;
                }
                if (old != null) remove(old, "replace");
                long sid;
                do {
                    sid = Integer.toUnsignedLong(random.nextInt());
                } while (sid == 0 || sessions.containsKey(sid));
                Subscription session = new Subscription();
                session.peer = peer;
                session.cid = parsed.cid;
                session.sid = sid;
                session.grant = grant;
                session.fps = parsed.fps;
                session.lastSeen = System.nanoTime();
                session.authorizedUntil = checked + 1_500_000_000L;
                sessions.put(sid, session);
                peers.put(peer, sid);
                telemetry.appSessions.merge(grant.code, 1, Integer::sum);
                ack(session);
                trace("subscribe", session, map());
            }
        } catch (ApiException failure) {
            error(peer, parsed.cid, failure);
        } catch (RuntimeException failure) {
            error(peer, parsed.cid, new ApiException(503, "server_busy", "视频鉴权暂不可用，请稍后重试"));
        } finally {
            synchronized (lock) {
                pending.remove(peer);
            }
        }
    }

    private void capacity(InetSocketAddress peer) {
        if (peers.containsKey(peer)) return;
        if (sessions.size() >= 64
                || sessions.values().stream()
                                .filter(
                                        session ->
                                                session.peer.getAddress().equals(peer.getAddress()))
                                .count()
                        >= 8) throw new ApiException(503, "server_busy", "观看会话已达上限，请稍后重试");
    }

    private void ack(Subscription session) {
        send(
                bytes(
                        map(
                                "v",
                                1,
                                "t",
                                "ack",
                                "cid",
                                session.cid,
                                "sid",
                                session.sid,
                                "status",
                                200,
                                "format",
                                "image/jpeg",
                                "fps",
                                session.fps,
                                "w",
                                session.grant.width)),
                session.peer);
    }

    private boolean send(byte[] bytes, InetSocketAddress peer) {
        DatagramSocket listener = socket;
        if (listener == null || listener.isClosed()) return false;
        try {
            listener.send(new DatagramPacket(bytes, bytes.length, peer));
            return true;
        } catch (IOException failure) {
            return false;
        }
    }

    private void error(InetSocketAddress peer, String cid, ApiException failure) {
        String code =
                failure.status() == 403
                        ? "forbidden"
                        : failure.status() == 404
                                ? "not_found"
                                : failure.status() == 401 && !failure.code().equals("token_expired")
                                        ? "unauthorized"
                                        : failure.code();
        send(
                bytes(
                        map(
                                "v",
                                1,
                                "t",
                                "err",
                                "cid",
                                cid,
                                "status",
                                failure.status(),
                                "error",
                                map("code", code, "message", failure.getMessage()))),
                peer);
    }

    private void remove(Subscription session, String reason) {
        sessions.remove(session.sid);
        peers.remove(session.peer, session.sid);
        telemetry.appSessions.computeIfPresent(
                session.grant.code, (code, count) -> count <= 1 ? null : count - 1);
        trace(reason, session, map());
        if (!telemetry.appSessions.containsKey(session.grant.code))
            lastTrace.remove(session.grant.deviceId);
    }

    private void trace(String event, Subscription session, Map<String, Object> extra) {
        Map<String, Object> payload =
                map(
                        "event",
                        event,
                        "device_code",
                        session.grant.code,
                        "sid",
                        session.sid,
                        "user_id",
                        session.grant.userId);
        payload.putAll(extra);
        monitor.record(
                bytes(payload),
                session.peer.toString(),
                map(
                        "protocol",
                        "udp",
                        "port",
                        telemetry.appPort,
                        "client_kind",
                        "app",
                        "identity_verified",
                        true,
                        "device_code",
                        session.grant.code,
                        "user_id",
                        session.grant.userId,
                        "path",
                        "/api/v1/device/video/stream",
                        "method",
                        event.toUpperCase(Locale.ROOT),
                        "note",
                        "App UDP会话或完整帧摘要，不记录令牌与JPEG负载"));
    }

    private void pumpSafely() {
        try {
            pump();
        } catch (RuntimeException failure) {
            telemetry.appError = "App视频转发暂不可用";
        }
    }

    private void pump() {
        long now = System.nanoTime();
        synchronized (lock) {
            for (Subscription session : new ArrayList<>(sessions.values())) {
                if (now - session.lastSeen >= 6_000_000_000L) {
                    remove(session, "timeout");
                    continue;
                }
                if (session.grant.expiry <= clock.instant().getEpochSecond()) {
                    error(
                            session.peer,
                            session.cid,
                            new ApiException(401, "token_expired", "视频令牌已过期"));
                    remove(session, "expired");
                    continue;
                }
                if (!frames.generation(session.grant.deviceId).equals(session.grant.generation)) {
                    error(
                            session.peer,
                            session.cid,
                            new ApiException(503, "video_not_enabled", "视频会话已变化，请重新订阅"));
                    remove(session, "video_changed");
                    continue;
                }
                if (now > session.authorizedUntil
                        || now - session.lastSent < (long) (1e9 / session.fps) - 1_000_000)
                    continue;
                FrameStore.Frame frame = frames.latest(session.grant.deviceId, true);
                if (frame == null
                        || frame.sequence == session.sequence
                        || Duration.between(frame.at, clock.instant()).toMillis()
                                        + frame.sourceAgeMs
                                > 2000) continue;
                byte[] jpeg = frame.jpeg();
                if (jpeg.length < 4 || jpeg.length > 262144) continue;
                int count = (jpeg.length + 1175) / 1176;
                boolean sent = true;
                for (int index = 0; index < count; index++) {
                    int size = Math.min(1176, jpeg.length - index * 1176);
                    ByteBuffer packet = ByteBuffer.allocate(24 + size).order(ByteOrder.BIG_ENDIAN);
                    packet.putInt(0x53505631)
                            .put((byte) 1)
                            .put((byte) 1)
                            .putInt((int) session.sid)
                            .putInt((int) frame.sequence)
                            .putInt(jpeg.length)
                            .putShort((short) index)
                            .putShort((short) count)
                            .putShort((short) size)
                            .put(jpeg, index * 1176, size);
                    if (!send(packet.array(), session.peer)) {
                        sent = false;
                        break;
                    }
                    telemetry.datagramsSent.incrementAndGet();
                }
                if (sent) {
                    session.sequence = frame.sequence;
                    session.lastSent = now;
                    session.sendErrors = 0;
                    telemetry.framesSent.incrementAndGet();
                    if (now - lastTrace.getOrDefault(session.grant.deviceId, 0L)
                            >= 1_000_000_000L) {
                        lastTrace.put(session.grant.deviceId, now);
                        trace(
                                "frame",
                                session,
                                map(
                                        "frame_id",
                                        frame.sequence & FirmwareProtocol.UINT32,
                                        "bytes",
                                        jpeg.length,
                                        "fragments",
                                        count));
                    }
                } else if (++session.sendErrors >= 3) remove(session, "send_failed");
            }
        }
    }

    private void refreshSafely() {
        List<Subscription> snapshot;
        synchronized (lock) {
            snapshot = new ArrayList<>(sessions.values());
        }
        long checked = System.nanoTime();
        for (Subscription session : snapshot) {
            ApiException failure = null;
            try {
                authorize(session.grant.token, session.grant.code, session.grant);
            } catch (ApiException error) {
                failure = error;
            } catch (RuntimeException error) {
                failure = new ApiException(503, "server_busy", "视频鉴权暂不可用");
            }
            synchronized (lock) {
                if (sessions.get(session.sid) != session) continue;
                if (failure != null) {
                    error(session.peer, session.cid, failure);
                    remove(session, "revoked");
                } else session.authorizedUntil = checked + 1_500_000_000L;
            }
        }
    }

    private static int jpegWidth(byte[] jpeg) {
        if (jpeg.length < 4 || (jpeg[0] & 255) != 255 || (jpeg[1] & 255) != 216) return 0;
        int index = 2;
        while (index + 3 < jpeg.length) {
            if ((jpeg[index] & 255) != 255) return 0;
            while (index < jpeg.length && (jpeg[index] & 255) == 255) index++;
            if (index >= jpeg.length) return 0;
            int marker = jpeg[index++] & 255;
            if (marker == 217 || marker == 218) return 0;
            if (marker == 1 || marker >= 208 && marker <= 215) continue;
            if (index + 2 > jpeg.length) return 0;
            int length = (jpeg[index] & 255) * 256 + (jpeg[index + 1] & 255);
            if (length < 2 || index + length > jpeg.length) return 0;
            if (Set.of(192, 193, 194, 195, 197, 198, 199, 201, 202, 203, 205, 206, 207)
                    .contains(marker))
                return length >= 8 ? (jpeg[index + 5] & 255) * 256 + (jpeg[index + 6] & 255) : 0;
            index += length;
        }
        return 0;
    }

    @Override
    public void close() {
        telemetry.appRunning = false;
        DatagramSocket listener = socket;
        if (listener != null) listener.close();
        timer.shutdownNow();
        workers.shutdownNow();
        synchronized (lock) {
            sessions.clear();
            peers.clear();
            pending.clear();
            telemetry.appSessions.clear();
        }
        try {
            workers.awaitTermination(2, TimeUnit.SECONDS);
            timer.awaitTermination(2, TimeUnit.SECONDS);
        } catch (InterruptedException failure) {
            Thread.currentThread().interrupt();
        }
    }
}
