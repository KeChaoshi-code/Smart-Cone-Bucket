package cn.riskplatform.gateway;

import static cn.riskplatform.common.Json.*;

import static org.junit.jupiter.api.Assertions.*;

import cn.riskplatform.common.ApiException;

import org.junit.jupiter.api.Test;

import java.util.*;

class DeploymentRoutesTest {
    @Test
    void compilesAllTurnsAndRejectsRoutesThatCannotFitFirmwareBudget() {
        var turns =
                DeploymentRoutes.normalize(
                        List.of(map("dir", "right", "atM", 1.0), map("dir", "left", "atM", 2.0)),
                        null,
                        3);
        var steps = DeploymentRoutes.route(3, turns);
        assertEquals(
                List.of("forward", "right", "forward", "left", "forward"),
                steps.stream().map(step -> step.get("action")).toList());
        var five =
                DeploymentRoutes.normalize(
                        List.of(
                                map("dir", "left", "atM", .1),
                                map("dir", "left", "atM", .2),
                                map("dir", "left", "atM", .3),
                                map("dir", "left", "atM", .4),
                                map("dir", "left", "atM", .5)),
                        null,
                        .6);
        assertEquals(
                "route_budget_exceeded",
                assertThrows(ApiException.class, () -> DeploymentRoutes.route(.6, five)).code());
        assertThrows(ApiException.class, () -> DeploymentRoutes.route(0, List.of()));
    }

    @Test
    void progressRequiresMatchingTaskAndRevisionAndPoseBecomesUnknownAfterManualMotion() {
        Map<String, Object> node =
                map(
                        "task_id",
                        "task",
                        "task_revision",
                        2,
                        "targetM",
                        3.0,
                        "steps",
                        DeploymentRoutes.route(3, List.of(map("dir", "right", "atM", 1.0))));
        Map<String, Object> raw =
                map(
                        "deployment_id",
                        "task",
                        "task_revision",
                        2,
                        "deployment_step",
                        3,
                        "step_progress_percent",
                        50);
        assertEquals(2, DeploymentRoutes.distance(node, raw).travelled());
        assertEquals(map("x", 1.0, "y", 1.0), DeploymentRoutes.pose(node, raw).get("pos"));
        raw.put("task_revision", 1);
        assertFalse(DeploymentRoutes.distance(node, raw).available());
        assertNull(DeploymentRoutes.pose(node, raw));
        raw.put("task_revision", 2);
        node.put("pose_uncertain", true);
        assertNull(DeploymentRoutes.pose(node, raw));
    }
}
