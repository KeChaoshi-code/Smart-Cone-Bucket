package cn.riskplatform.media;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.config.PlatformSettings;
import cn.riskplatform.diagnostics.DebugBuffer;

import java.io.IOException;
import java.net.*;
import java.util.*;
import java.util.concurrent.*;

/** UDP binds are activated only after both HTTP applications have started successfully. */
public final class VideoTransportRuntime implements AutoCloseable {
    private final UdpVideoReceiver receiver;
    private final AppVideoRelay app;
    private final PlatformSettings settings;
    private final DebugBuffer monitor;
    private final ExecutorService worker = Executors.newVirtualThreadPerTaskExecutor();
    private final ScheduledExecutorService timer =
            Executors.newSingleThreadScheduledExecutor(
                    Thread.ofPlatform().daemon().name("udp-frame-expiry").factory());
    private DatagramSocket socket;

    public VideoTransportRuntime(
            UdpVideoReceiver receiver,
            AppVideoRelay app,
            PlatformSettings settings,
            DebugBuffer monitor) {
        this.receiver = receiver;
        this.app = app;
        this.settings = settings;
        this.monitor = monitor;
    }

    public void start() {
        if (Set.of("false", "0")
                        .contains(settings.get("RISK_UDP_ENABLED", "true").toLowerCase(Locale.ROOT))
                || Set.of("false", "0")
                        .contains(
                                settings.get("BUSINESS_GATEWAY_ENABLED", "true")
                                        .toLowerCase(Locale.ROOT))) return;
        String host = settings.get("VIDEO_UDP_HOST", "0.0.0.0"),
                businessHost =
                        settings.get(
                                "RISK_BUSINESS_HOST",
                                settings.get("BUSINESS_GATEWAY_HOST", "0.0.0.0"));
        if (!Set.of("127.0.0.1", "0.0.0.0").contains(host)
                || !Set.of("127.0.0.1", "0.0.0.0").contains(businessHost))
            throw new IllegalArgumentException("Invalid UDP bind configuration");
        try {
            DatagramSocket listener = new DatagramSocket(null);
            listener.bind(new InetSocketAddress(host, settings.port("VIDEO_UDP_PORT", 8083)));
            socket = listener;
            receiver.host = host;
            receiver.port = listener.getLocalPort();
            receiver.running = true;
            app.start(
                    businessHost,
                    settings.port(
                            "RISK_BUSINESS_PORT", settings.port("BUSINESS_GATEWAY_PORT", 8082)));
            worker.execute(() -> receive(listener));
            timer.scheduleWithFixedDelay(receiver::expire, 100, 100, TimeUnit.MILLISECONDS);
        } catch (IOException failure) {
            close();
            throw new IllegalStateException(
                    "UDP video listener could not start; verify configured ports are available");
        }
    }

    private void receive(DatagramSocket listener) {
        byte[] bytes = new byte[UdpVideoReceiver.HEADER_BYTES + UdpVideoReceiver.CHUNK_BYTES + 1];
        Map<String, Long> traced = new HashMap<>();
        while (!listener.isClosed())
            try {
                DatagramPacket packet = new DatagramPacket(bytes, bytes.length);
                listener.receive(packet);
                Map<String, Object> result =
                        receiver.receive(Arrays.copyOf(packet.getData(), packet.getLength()));
                if (result == null) continue;
                String code = (String) result.get("device_code");
                long now = System.nanoTime();
                if (now - traced.getOrDefault(code, 0L) >= 1_000_000_000L) {
                    if (traced.size() >= 128) traced.clear();
                    traced.put(code, now);
                    monitor.record(
                            bytes(result),
                            packet.getSocketAddress().toString(),
                            map(
                                    "protocol",
                                    "udp",
                                    "port",
                                    receiver.port,
                                    "client_kind",
                                    "device",
                                    "device_code",
                                    code,
                                    "device_type",
                                    result.get("device_type"),
                                    "path",
                                    "SCU1/video",
                                    "method",
                                    "FRAME",
                                    "note",
                                    "已校验完整UDP JPEG，仅保留每设备每秒一条摘要"));
                }
            } catch (IOException failure) {
                if (listener.isClosed()) return;
                receiver.error = "UDP接收发生网络错误";
            } catch (RuntimeException failure) {
                receiver.error = "UDP帧处理暂不可用";
            }
    }

    @Override
    public void close() {
        receiver.running = false;
        if (socket != null) socket.close();
        app.close();
        worker.shutdownNow();
        timer.shutdownNow();
        try {
            worker.awaitTermination(2, TimeUnit.SECONDS);
        } catch (InterruptedException failure) {
            Thread.currentThread().interrupt();
        }
    }
}
