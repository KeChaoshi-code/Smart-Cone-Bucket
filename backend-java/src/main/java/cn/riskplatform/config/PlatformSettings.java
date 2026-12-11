package cn.riskplatform.config;

import java.io.IOException;
import java.net.URI;
import java.net.URLDecoder;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;

/** Literal dotenv reader; never executes shell or exposes values in exceptions. */
public final class PlatformSettings {
    private final Map<String, String> values;

    public PlatformSettings(Path project, Map<String, String> environment) {
        values = new HashMap<>();
        Path file = project.resolve(".env");
        if (Files.isRegularFile(file)) {
            try {
                for (String line : Files.readAllLines(file)) {
                    line = line.strip();
                    if (line.startsWith("export ")) line = line.substring(7).stripLeading();
                    int separator = line.indexOf('=');
                    if (separator <= 0 || line.startsWith("#")) continue;
                    values.put(
                            line.substring(0, separator).strip(),
                            literal(line.substring(separator + 1).strip()));
                }
            } catch (IOException error) {
                throw new IllegalStateException("Cannot read project configuration");
            }
        }
        values.putAll(environment);
    }

    static String literal(String value) {
        if (value.isEmpty()) return "";
        if (value.startsWith("'")) {
            int end = value.indexOf('\'', 1);
            if (end < 0 || !value.substring(end + 1).strip().matches("(?:#.*)?"))
                throw new IllegalArgumentException("Invalid dotenv quoting");
            return value.substring(1, end);
        }
        if (value.startsWith("\"")) {
            StringBuilder out = new StringBuilder();
            boolean escaped = false;
            for (int i = 1; i < value.length(); i++) {
                char next = value.charAt(i);
                if (escaped) {
                    if (next != '\\' && next != '"' && next != '$' && next != '`') out.append('\\');
                    out.append(next);
                    escaped = false;
                } else if (next == '\\') escaped = true;
                else if (next == '"') {
                    if (!value.substring(i + 1).strip().matches("(?:#.*)?"))
                        throw new IllegalArgumentException("Invalid dotenv value");
                    return out.toString();
                } else out.append(next);
            }
            throw new IllegalArgumentException("Invalid dotenv quoting");
        }
        String result = value.split("#", 2)[0].strip();
        if (result.chars().anyMatch(Character::isWhitespace))
            throw new IllegalArgumentException("Invalid dotenv value");
        return result;
    }

    public String get(String name, String fallback) {
        return values.getOrDefault(name, fallback);
    }

    public String secret() {
        String result = get("SECRET_KEY", "");
        if (result.getBytes(StandardCharsets.UTF_8).length < 32)
            throw new IllegalStateException("Authentication configuration is incomplete");
        return result;
    }

    public String bindingKey() {
        return get("BINDING_CODE_KEY", "").isEmpty() ? secret() : get("BINDING_CODE_KEY", "");
    }

    public int port(String name, int fallback) {
        try {
            int value = Integer.parseInt(get(name, "" + fallback));
            if (value < 0 || value > 65535) throw new NumberFormatException();
            return value;
        } catch (NumberFormatException ignored) {
            throw new IllegalArgumentException("Invalid port configuration: " + name);
        }
    }

    public DatabaseConnection database() {
        try {
            String raw = get("DATABASE_URL", "");
            if (!(raw.startsWith("postgresql+psycopg://") || raw.startsWith("postgresql://")))
                throw new IllegalArgumentException();
            URI url = URI.create(raw.replaceFirst("postgresql\\+psycopg:", "postgresql:"));
            String[] credentials = url.getRawUserInfo().split(":", 2);
            if (url.getHost() == null
                    || url.getPath() == null
                    || url.getPath().length() < 2
                    || url.getFragment() != null
                    || credentials[0].isEmpty()) throw new IllegalArgumentException();
            Map<String, String> aliases =
                    Map.of(
                            "application_name",
                            "ApplicationName",
                            "connect_timeout",
                            "connectTimeout");
            Set<String> supported =
                    Set.of(
                            "sslmode",
                            "ssl",
                            "sslcert",
                            "sslkey",
                            "sslrootcert",
                            "sslpassword",
                            "sslfactoryarg",
                            "options",
                            "ApplicationName",
                            "connectTimeout",
                            "socketTimeout",
                            "tcpKeepAlive",
                            "targetServerType",
                            "loadBalanceHosts",
                            "channelBinding",
                            "gssEncMode");
            List<String> options = new ArrayList<>();
            Set<String> seen = new HashSet<>();
            if (url.getRawQuery() != null)
                for (String pair : url.getRawQuery().split("&", -1)) {
                    String[] parts = pair.split("=", 2);
                    String name = URLDecoder.decode(parts[0], StandardCharsets.UTF_8);
                    name = aliases.getOrDefault(name, name);
                    if (parts.length != 2 || !supported.contains(name) || !seen.add(name))
                        throw new IllegalArgumentException();
                    options.add(
                            name
                                    + "="
                                    + URLEncoder.encode(
                                            URLDecoder.decode(parts[1], StandardCharsets.UTF_8),
                                            StandardCharsets.UTF_8));
                }
            return new DatabaseConnection(
                    "jdbc:postgresql://"
                            + url.getHost()
                            + ":"
                            + (url.getPort() == -1 ? 5432 : url.getPort())
                            + url.getRawPath()
                            + (options.isEmpty() ? "" : "?" + String.join("&", options)),
                    URLDecoder.decode(credentials[0].replace("+", "%2B"), StandardCharsets.UTF_8),
                    credentials.length == 2
                            ? URLDecoder.decode(
                                    credentials[1].replace("+", "%2B"), StandardCharsets.UTF_8)
                            : "");
        } catch (RuntimeException ignored) {
            throw new IllegalStateException("Database configuration is incomplete or invalid");
        }
    }

    public static final class DatabaseConnection {
        private final String url, user, password;

        private DatabaseConnection(String url, String user, String password) {
            this.url = url;
            this.user = user;
            this.password = password;
        }

        public String url() {
            return url;
        }

        public String user() {
            return user;
        }

        public String password() {
            return password;
        }

        @Override
        public String toString() {
            return "DatabaseConnection[redacted]";
        }
    }
}
