package cn.riskplatform.api;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.domain.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.*;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.time.Instant;
import java.util.*;

@RestController
public final class DeviceQueries {
    private final AuthenticationService auth;
    private final DeviceRepository devices;
    private final Database db;

    public DeviceQueries(AuthenticationService auth, DeviceRepository devices, Database db) {
        this.auth = auth;
        this.devices = devices;
        this.db = db;
    }

    @GetMapping("/api/v1/devices")
    public ResponseEntity<byte[]> list(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        String restriction =
                user.scoped()
                        ? " WHERE id=? OR id IN (SELECT m.device_id FROM cone_operation_devices m"
                                + " JOIN cone_operations o ON o.id=m.operation_id WHERE"
                                + " o.master_device_id=? AND o.operation_status IN"
                                + " ('created','grouping','ready','active','returning','paused'))"
                        : "";
        List<Object> args = new ArrayList<>();
        if (user.scoped()) {
            long id = auth.boundDevice(user, false);
            args.add(id);
            args.add(id);
        }
        args.add(Http.limit(request));
        args.add(Http.offset(request));
        return Http.json(
                db.rows(
                        "SELECT id,device_code,name,device_type,enabled,created_at,updated_at FROM"
                                + " devices"
                                + restriction
                                + " ORDER BY id LIMIT ? OFFSET ?",
                        args.toArray()));
    }

    @GetMapping("/api/v1/devices/{id}")
    public ResponseEntity<byte[]> device(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        return Http.json(DeviceRepository.publicDevice(devices.byId(Validation.id(id), false)));
    }

    @GetMapping("/api/v1/devices/{id}/status")
    public ResponseEntity<byte[]> status(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        devices.byId(Validation.id(id), false);
        return Http.json(devices.status(Validation.id(id)));
    }

    @GetMapping("/api/v1/device-statuses")
    public ResponseEntity<byte[]> statuses(HttpServletRequest request) {
        Principal user = Http.user(request, auth, false);
        List<Object> args = new ArrayList<>();
        String restriction = "";
        if (user.scoped()) {
            long own = auth.boundDevice(user, false);
            restriction =
                    " WHERE device_id=? OR device_id IN (SELECT m.device_id FROM"
                        + " cone_operation_devices m JOIN cone_operations o ON o.id=m.operation_id"
                        + " WHERE o.master_device_id=? AND o.operation_status IN"
                        + " ('created','grouping','ready','active','returning','paused'))";
            args.add(own);
            args.add(own);
        }
        args.add(Http.limit(request));
        args.add(Http.offset(request));
        return Http.json(
                db.rows(
                        "SELECT "
                                + DeviceRepository.STATUS
                                + " FROM device_status"
                                + restriction
                                + " ORDER BY device_id LIMIT ? OFFSET ?",
                        args.toArray()));
    }

    @GetMapping("/api/v1/devices/{id}/positions")
    public ResponseEntity<byte[]> positions(HttpServletRequest request, @PathVariable String id) {
        Http.user(request, auth, false);
        long deviceId = Validation.id(id);
        devices.byId(deviceId, false);
        List<Object> args = new ArrayList<>();
        args.add(deviceId);
        StringBuilder sql =
                new StringBuilder(
                        "SELECT "
                                + DeviceRepository.POSITION
                                + " FROM device_positions WHERE device_id=?");
        Instant start =
                request.getParameter("start_time") == null
                        ? null
                        : instant(request.getParameter("start_time"));
        Instant end =
                request.getParameter("end_time") == null
                        ? null
                        : instant(request.getParameter("end_time"));
        if (start != null && end != null && start.isAfter(end))
            throw new ApiException(400, "INVALID_TIME_RANGE", "开始时间不能晚于结束时间");
        if (start != null) {
            sql.append(" AND recorded_at>=?");
            args.add(Database.timestamp(start));
        }
        if (end != null) {
            sql.append(" AND recorded_at<=?");
            args.add(Database.timestamp(end));
        }
        sql.append(" ORDER BY recorded_at DESC,id DESC LIMIT ?");
        args.add(Http.queryInt(request, "limit", 100, 1, 1000));
        return Http.json(db.rows(sql.toString(), args.toArray()));
    }
}
