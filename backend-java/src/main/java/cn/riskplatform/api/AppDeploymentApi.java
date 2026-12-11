package cn.riskplatform.api;

import cn.riskplatform.domain.AppDeploymentService;
import cn.riskplatform.security.AuthenticationService;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

@RestController
public final class AppDeploymentApi {
    private final AuthenticationService auth;
    private final AppDeploymentService deployments;

    public AppDeploymentApi(AuthenticationService auth, AppDeploymentService deployments) {
        this.auth = auth;
        this.deployments = deployments;
    }

    @PostMapping("/api/v1/deployments")
    public ResponseEntity<byte[]> create(HttpServletRequest request) {
        return Http.json(
                201, deployments.create(Http.user(request, auth, true), Http.body(request)));
    }

    @GetMapping("/api/v1/deployments")
    public ResponseEntity<byte[]> list(HttpServletRequest request) {
        return Http.json(
                deployments.list(
                        Http.user(request, auth, true),
                        request.getParameter("state"),
                        Http.queryInt(request, "page", 1, 1, 100000),
                        Http.queryInt(request, "size", 20, 1, 200)));
    }

    @GetMapping({"/api/v1/deployments/{id}", "/api/v1/deployments/{id}/record"})
    public ResponseEntity<byte[]> get(HttpServletRequest request, @PathVariable String id) {
        return Http.json(deployments.get(Http.user(request, auth, true), id));
    }

    @DeleteMapping("/api/v1/deployments/{id}")
    public ResponseEntity<byte[]> delete(HttpServletRequest request, @PathVariable String id) {
        deployments.delete(Http.user(request, auth, true), id);
        return Http.empty();
    }

    @PostMapping("/api/v1/deployments/{id}/{action}")
    public ResponseEntity<byte[]> action(
            HttpServletRequest request, @PathVariable String id, @PathVariable String action) {
        var result =
                deployments.action(Http.user(request, auth, true), id, action, Http.body(request));
        return Http.json(result.status(), result.body());
    }

    @PostMapping("/api/v1/deployments/{id}/manual/{action}")
    public ResponseEntity<byte[]> manual(
            HttpServletRequest request, @PathVariable String id, @PathVariable String action) {
        return Http.json(
                202,
                deployments.manual(Http.user(request, auth, true), id, action, Http.body(request)));
    }
}
