package cn.riskplatform.realtime;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.config.PlatformSettings;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import org.springframework.web.socket.*;
import org.springframework.web.socket.handler.TextWebSocketHandler;

import java.time.Clock;
import java.util.*;
import java.util.concurrent.*;

/** Bounded authenticated streams. Slow consumers reconnect and resynchronize. */
public final class RealtimeSocketHub extends TextWebSocketHandler implements AutoCloseable {
    private final AuthenticationService auth;
    private final Database db;
    private final DomainEvents events;
    private final Clock clock;
    private final Set<String> origins;
    private final Map<String, Client> clients = new ConcurrentHashMap<>();
    private final ScheduledExecutorService timer =
            Executors.newSingleThreadScheduledExecutor(
                    Thread.ofPlatform().name("risk-ws-deadlines").factory());
    private final ExecutorService writers = Executors.newVirtualThreadPerTaskExecutor();
    private final AutoCloseable subscription;

    private static final class Client {
        final WebSocketSession socket;
        final BlockingQueue<Map<String, Object>> queue = new ArrayBlockingQueue<>(128);
        volatile Principal principal;
        volatile String token, streamId;
        volatile Long bindingId;
        volatile Future<?> writer;
        volatile ScheduledFuture<?> deadline;
        long sequence;

        Client(WebSocketSession socket) {
            this.socket = socket;
        }
    }

    public RealtimeSocketHub(
            AuthenticationService auth,
            Database db,
            DomainEvents events,
            Clock clock,
            PlatformSettings settings) {
        this.auth = auth;
        this.db = db;
        this.events = events;
        this.clock = clock;
        String defaults =
                "http://47.108.26.28:8080,http://172.26.220.59:8080,http://127.0.0.1:8080,http://localhost:8080,http://127.0.0.1:8081,http://localhost:8081,http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:4173,http://localhost:4173,http://127.0.0.1:8000,http://localhost:8000";
        origins =
                new HashSet<>(
                        Arrays.asList(settings.get("WS_ALLOWED_ORIGINS", defaults).split(",")));
        subscription = events.subscribe(this::publish);
    }

    @Override
    public void afterConnectionEstablished(WebSocketSession socket) throws Exception {
        String origin = socket.getHandshakeHeaders().getOrigin();
        if (origin != null && !origins.contains(origin)) {
            socket.close(new CloseStatus(4403));
            return;
        }
        if (socket.getUri() == null || socket.getUri().getRawQuery() != null) {
            socket.close(new CloseStatus(4400));
            return;
        }
        socket.setTextMessageSizeLimit(4096);
        socket.setBinaryMessageSizeLimit(4096);
        Client client = new Client(socket);
        clients.put(socket.getId(), client);
        client.deadline = timer.schedule(() -> terminate(client, 4401), 5, TimeUnit.SECONDS);
    }

    @Override
    protected void handleTextMessage(WebSocketSession socket, TextMessage message) {
        Client client = clients.get(socket.getId());
        if (client == null) return;
        try {
            if (message.getPayload().length() > 4096)
                throw ApiException.invalid("Message too large");
            Map<String, Object> value =
                    object(message.getPayload().getBytes(java.nio.charset.StandardCharsets.UTF_8));
            if (client.principal == null) {
                if (!value.keySet().equals(Set.of("type", "token"))
                        || !"authenticate".equals(value.get("type"))
                        || !(value.get("token") instanceof String token))
                    throw ApiException.invalid("Authentication message required");
                Principal user = auth.principal("Bearer " + token, false);
                client.token = token;
                client.bindingId = binding(user);
                client.streamId =
                        user.scoped() ? LegacyCryptography.identifier() : events.streamId();
                client.principal = user;
                client.deadline.cancel(false);
                socket.sendMessage(
                        new TextMessage(
                                write(
                                        map(
                                                "type",
                                                "ready",
                                                "timestamp",
                                                clock.instant().toString(),
                                                "data",
                                                map("scope", user.scoped() ? "user" : "global"),
                                                "stream_id",
                                                client.streamId,
                                                "sequence",
                                                user.scoped() ? 0 : events.sequence()))));
                client.writer = writers.submit(() -> drain(client));
                scheduleValidation(client);
            } else {
                if (!value.equals(map("type", "ping"))) {
                    terminate(client, 4400);
                    return;
                }
                enqueue(
                        client,
                        map(
                                "type",
                                "pong",
                                "timestamp",
                                clock.instant().toString(),
                                "data",
                                Map.of()));
            }
        } catch (org.springframework.dao.DataAccessException ignored) {
            terminate(client, 1013);
        } catch (Exception ignored) {
            terminate(client, client.principal == null ? 4401 : 4400);
        }
    }

    @Override
    protected void handleBinaryMessage(WebSocketSession session, BinaryMessage message) {
        Client client = clients.get(session.getId());
        if (client != null) terminate(client, 4400);
    }

    private Long binding(Principal principal) {
        if (!principal.scoped()) return null;
        Map<String, Object> row =
                db.one(
                        "SELECT b.id FROM device_bindings b JOIN devices d ON d.id=b.device_id"
                            + " WHERE b.user_id=? AND b.binding_status='active' AND d.enabled=true",
                        principal.id());
        return row == null ? null : number(row, "id", 0);
    }

    private void publish(DomainEvents.Event event) {
        for (Client client : clients.values()) {
            Principal user = client.principal;
            if (user == null) continue;
            if (user.scoped()
                    && event.recipients().stream()
                            .noneMatch(
                                    recipient ->
                                            recipient.userId() == user.id()
                                                    && Objects.equals(
                                                            client.bindingId,
                                                            recipient.bindingId()))) continue;
            synchronized (client) {
                long sequence = user.scoped() ? ++client.sequence : event.sequence();
                enqueue(
                        client,
                        map(
                                "type",
                                event.type(),
                                "timestamp",
                                event.timestamp(),
                                "data",
                                event.data(),
                                "stream_id",
                                client.streamId,
                                "sequence",
                                sequence));
            }
        }
    }

    private void enqueue(Client client, Map<String, Object> value) {
        if (!client.queue.offer(value)) terminate(client, 1013);
    }

    private void drain(Client client) {
        try {
            while (!Thread.currentThread().isInterrupted() && client.socket.isOpen()) {
                Map<String, Object> message = client.queue.take();
                if (!validate(client, 1013)) return;
                client.socket.sendMessage(new TextMessage(write(message)));
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        } catch (Exception ignored) {
            terminate(client, 1013);
        }
    }

    private boolean validate(Client client, int invalidCode) {
        if (clock.instant().getEpochSecond() >= client.principal.expiresAt()) {
            terminate(client, 4401);
            return false;
        }
        try {
            Principal current = auth.principal("Bearer " + client.token, false);
            if (current.scoped() != client.principal.scoped()
                    || !Objects.equals(binding(current), client.bindingId)) {
                terminate(client, 1013);
                return false;
            }
            return true;
        } catch (org.springframework.dao.DataAccessException ignored) {
            terminate(client, 1013);
            return false;
        } catch (Exception ignored) {
            terminate(client, invalidCode);
            return false;
        }
    }

    private void scheduleValidation(Client client) {
        long delay =
                Math.max(
                        1,
                        Math.min(
                                30,
                                client.principal.expiresAt() - clock.instant().getEpochSecond()));
        client.deadline =
                timer.schedule(
                        () -> {
                            if (validate(client, 4401)) scheduleValidation(client);
                        },
                        delay,
                        TimeUnit.SECONDS);
    }

    private void terminate(Client client, int code) {
        clients.remove(client.socket.getId(), client);
        if (client.deadline != null) client.deadline.cancel(false);
        if (client.writer != null) client.writer.cancel(true);
        client.queue.clear();
        try {
            if (client.socket.isOpen()) client.socket.close(new CloseStatus(code));
        } catch (Exception ignored) {
        }
    }

    public void closeUser(long userId) {
        clients.values().stream()
                .filter(client -> client.principal != null && client.principal.id() == userId)
                .toList()
                .forEach(client -> terminate(client, 1013));
    }

    @Override
    public void afterConnectionClosed(WebSocketSession socket, CloseStatus status) {
        Client client = clients.get(socket.getId());
        if (client != null) terminate(client, status.getCode());
    }

    @Override
    public void handleTransportError(WebSocketSession socket, Throwable exception) {
        Client client = clients.get(socket.getId());
        if (client != null) terminate(client, 1013);
    }

    @Override
    public void close() throws Exception {
        clients.values().forEach(client -> terminate(client, 1001));
        subscription.close();
        timer.shutdownNow();
        writers.shutdownNow();
        writers.awaitTermination(2, TimeUnit.SECONDS);
    }
}
