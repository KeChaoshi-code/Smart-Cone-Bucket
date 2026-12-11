package cn.riskplatform.config;

import cn.riskplatform.security.LegacyCryptography;

/** A control epoch belongs to one JVM lifetime, shared by both HTTP entrances. */
public final class RuntimeIdentity {
    private final String serverSession = LegacyCryptography.identifier();
    private volatile boolean ready;

    public String serverSession() {
        return serverSession;
    }

    public boolean ready() {
        return ready;
    }

    public void ready(boolean value) {
        ready = value;
    }
}
