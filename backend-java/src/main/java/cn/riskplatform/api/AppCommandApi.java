package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.domain.AppCommands;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.*;

@RestController
public final class AppCommandApi {
    private final AuthenticationService auth;
    private final AppCommands commands;

    public AppCommandApi(AuthenticationService auth, AppCommands commands) {
        this.auth = auth;
        this.commands = commands;
    }

    @PostMapping("/api/v1/device/command")
    public ResponseEntity<byte[]> command(HttpServletRequest request) {
        Principal user = Http.user(request, auth, true);
        Map<String, Object> value = Http.body(request);
        Validation.identity(value, null);
        try {
            return Http.json(commands.execute(user, value));
        } catch (ApiException error) {
            if (error.status() != 400
                    && error.status() != 409
                    && !(error.status() == 422 && error.code().equals("VALIDATION_ERROR")))
                throw error;
            String reason =
                    Map.of(
                                    "deployment_in_progress",
                                    "task_running",
                                    "segment_not_awaiting_confirmation",
                                    "not_waiting_confirm",
                                    "stop_before_reset",
                                    "busy",
                                    "bad_request",
                                    "param_out_of_range",
                                    "VALIDATION_ERROR",
                                    "bad_request")
                            .getOrDefault(error.code(), error.code());
            if (reason.equals("bad_request")
                    && value.get("segments") instanceof List<?> segments
                    && segments.size() > 10) reason = "too_many_segments";
            return Http.json(
                    map("accepted", false, "reason", reason, "message", error.getMessage()));
        }
    }
}
