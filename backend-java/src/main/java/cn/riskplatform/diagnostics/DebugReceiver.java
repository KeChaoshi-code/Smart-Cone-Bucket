package cn.riskplatform.diagnostics;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.common.*;

import com.sun.net.httpserver.*;

import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;

/** Explicit administrator-operated listener. Received bytes never enter business services. */
public final class DebugReceiver implements AutoCloseable {
    public final DebugBuffer buffer;
    private final ExecutorService workers = Executors.newVirtualThreadPerTaskExecutor();
    private final ScheduledExecutorService deadlines =
            Executors.newSingleThreadScheduledExecutor(
                    Thread.ofPlatform().daemon().name("debug-deadlines").factory());
    private final Set<Socket> clients = ConcurrentHashMap.newKeySet();
    private final Semaphore permits = new Semaphore(32);
    private HttpServer http;
    private ServerSocket tcp;
    private DatagramSocket udp;
    private volatile boolean running;

    public DebugReceiver(DebugBuffer buffer) {
        this.buffer = buffer;
    }

    public synchronized Map<String, Object> start(String protocol, String host, int port) {
        Map<String, Object> current = buffer.state();
        if (running) {
            if (protocol.equals(current.get("protocol"))
                    && host.equals(current.get("host"))
                    && port == number(current, "port", 0)) return current;
            throw new ApiException(409, "DEBUG_ALREADY_LISTENING", "请先停止当前监听，再更改协议或端口");
        }
        try {
            InetSocketAddress address = new InetSocketAddress(host, port);
            if (protocol.equals("http")) {
                http = HttpServer.create(address, 32);
                http.setExecutor(workers);
                http.createContext("/", this::receiveHttp);
            } else if (protocol.equals("tcp")) {
                tcp = new ServerSocket();
                tcp.setReuseAddress(true);
                tcp.bind(address, 32);
            } else {
                udp = new DatagramSocket(null);
                udp.bind(address);
            }
            running = true;
            buffer.listener(protocol, host, port, true);
            if (http != null) http.start();
            else if (tcp != null) {
                ServerSocket listener = tcp;
                workers.execute(() -> receiveTcp(listener));
            } else {
                DatagramSocket listener = udp;
                workers.execute(() -> receiveUdp(listener));
            }
            return buffer.state();
        } catch (IOException | RuntimeException failure) {
            stop();
            throw new ApiException(409, "DEBUG_PORT_UNAVAILABLE", "无法监听此端口，请检查端口占用或权限");
        }
    }

    private void receiveHttp(HttpExchange exchange) throws IOException {
        if (!permits.tryAcquire()) {
            exchange.sendResponseHeaders(503, -1);
            exchange.close();
            return;
        }
        ScheduledFuture<?> deadline = deadlines.schedule(exchange::close, 10, TimeUnit.SECONDS);
        try {
            byte[] body = exchange.getRequestBody().readNBytes(65537);
            boolean oversized = body.length > 65536;
            int status = oversized ? 413 : 200;
            Map<String, Object> query = map();
            String raw = exchange.getRequestURI().getRawQuery();
            if (raw != null && raw.length() <= 4096) {
                String[] fields = raw.split("&");
                if (fields.length <= 100)
                    for (String pair : fields) {
                        String[] item = pair.split("=", 2);
                        query.put(
                                URLDecoder.decode(item[0], StandardCharsets.UTF_8),
                                item.length == 2
                                        ? URLDecoder.decode(item[1], StandardCharsets.UTF_8)
                                        : "");
                    }
            }
            String type = exchange.getRequestHeaders().getFirst("Content-Type");
            buffer.record(
                    oversized ? new byte[0] : body,
                    exchange.getRemoteAddress().toString(),
                    map(
                            "method",
                            exchange.getRequestMethod(),
                            "path",
                            AuditLog.safe(exchange.getRequestURI().getPath()),
                            "query",
                            DebugBuffer.sanitize(query),
                            "content_type",
                            type == null ? "" : AuditLog.safe(type),
                            "status",
                            status,
                            "note",
                            oversized ? "请求体超过64KiB，未保存" : ""));
            byte[] response = bytes(map("accepted", !oversized, "debug_only", true));
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.getResponseHeaders().set("Cache-Control", "no-store");
            exchange.getResponseHeaders().set("Connection", "close");
            exchange.sendResponseHeaders(status, response.length);
            exchange.getResponseBody().write(response);
        } catch (IllegalArgumentException ignored) {
            exchange.sendResponseHeaders(400, -1);
        } finally {
            deadline.cancel(false);
            exchange.close();
            permits.release();
        }
    }

    private void receiveTcp(ServerSocket listener) {
        while (!listener.isClosed())
            try {
                Socket client = listener.accept();
                if (!permits.tryAcquire()) {
                    client.close();
                    continue;
                }
                clients.add(client);
                buffer.clients(clients.size());
                workers.execute(
                        () -> {
                            try (client) {
                                client.setSoTimeout(60000);
                                byte[] chunk = new byte[8192];
                                int size;
                                while (running
                                        && (size = client.getInputStream().read(chunk)) != -1)
                                    buffer.record(
                                            Arrays.copyOf(chunk, size),
                                            client.getRemoteSocketAddress().toString(),
                                            map("note", "TCP字节流分块，非应用消息边界"));
                            } catch (IOException ignored) {
                            } finally {
                                clients.remove(client);
                                buffer.clients(clients.size());
                                permits.release();
                            }
                        });
            } catch (IOException failure) {
                if (listener.isClosed()) return;
            }
    }

    private void receiveUdp(DatagramSocket listener) {
        byte[] bytes = new byte[65536];
        while (!listener.isClosed())
            try {
                DatagramPacket packet = new DatagramPacket(bytes, bytes.length);
                listener.receive(packet);
                buffer.record(
                        Arrays.copyOf(packet.getData(), packet.getLength()),
                        packet.getSocketAddress().toString(),
                        map());
            } catch (IOException failure) {
                if (listener.isClosed()) return;
            }
    }

    public synchronized Map<String, Object> stop() {
        running = false;
        if (http != null) {
            http.stop(0);
            http = null;
        }
        try {
            if (tcp != null) tcp.close();
        } catch (IOException ignored) {
        } finally {
            tcp = null;
        }
        if (udp != null) {
            udp.close();
            udp = null;
        }
        for (Socket client : clients)
            try {
                client.close();
            } catch (IOException ignored) {
            }
        Map<String, Object> current = buffer.state();
        buffer.listener(
                (String) current.get("protocol"),
                (String) current.get("host"),
                (int) number(current, "port", 8083),
                false);
        return buffer.state();
    }

    @Override
    public void close() {
        stop();
        deadlines.shutdownNow();
        workers.shutdownNow();
        try {
            workers.awaitTermination(2, TimeUnit.SECONDS);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
    }
}
