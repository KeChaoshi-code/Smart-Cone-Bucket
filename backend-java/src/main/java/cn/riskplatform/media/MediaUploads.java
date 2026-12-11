package cn.riskplatform.media;

import static cn.riskplatform.common.Json.*;

import cn.riskplatform.common.*;
import cn.riskplatform.gateway.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.security.LegacyCryptography;

import java.time.*;
import java.util.*;

/** Bounded, sequential JPEG assembly; completed chunks are idempotent. */
public final class MediaUploads {
    private final Database db;
    private final GatewayEngine gateway;
    private final GatewayStore store;
    private final CommandQueue commands;
    private final FrameStore frames;
    private final Clock clock;

    public MediaUploads(
            Database db,
            GatewayEngine gateway,
            GatewayStore store,
            CommandQueue commands,
            FrameStore frames,
            Clock clock) {
        this.db = db;
        this.gateway = gateway;
        this.store = store;
        this.commands = commands;
        this.frames = frames;
        this.clock = clock;
    }

    public Map<String, Object> upload(Map<String, Object> input, boolean video) {
        Validation.identity(input, "CONE-M-001");
        Validation.hex(input, "boot_id", 16);
        Validation.integer(input, "request_seq", 1, FirmwareProtocol.UINT32);
        Validation.hex(input, "nonce", 16);
        Validation.hex(input, "image_id", 32);
        String kind = Validation.choice(input, "kind", "snapshot", "snapshot", "video");
        if (video != kind.equals("video")) throw ApiException.invalid("图片上传入口与 kind 不一致");
        int chunkSize =
                (int)
                        Validation.integer(
                                input,
                                "chunk_size",
                                video ? 2048 : 1024,
                                video ? 2048 : 1024,
                                video ? 2048 : 1024);
        int total = (int) Validation.integer(input, "total_bytes", 4, video ? 12288 : 49152),
                count = (int) Validation.integer(input, "chunk_count", 1, 48),
                index = (int) Validation.integer(input, "chunk_index", 0, 47);
        if (count != (total + chunkSize - 1) / chunkSize || index >= count)
            throw ApiException.invalid("图片分片布局无效");
        String digest = Validation.hex(input, "sha256", 64).toLowerCase(Locale.ROOT),
                image = (String) input.get("image_id");
        int sourceAge = (int) Validation.integer(input, "source_age_ms", 0, 0, 120000);
        byte[] chunk;
        try {
            chunk = Base64.getDecoder().decode(Validation.text(input, "data", 1, 2800, false));
        } catch (IllegalArgumentException error) {
            throw new ApiException(400, "invalid_image_data", "图片分片不是有效 Base64");
        }
        if (chunk.length != Math.min(chunkSize, total - index * chunkSize))
            throw new ApiException(400, "invalid_chunk_size", "图片分片长度与布局不一致");
        return db.transaction(
                () -> {
                    GatewayEngine.Identity identity = gateway.prepareIdentity(input, false);
                    GatewayState state = identity.state();
                    byte[] existing = null;
                    String existingDigest = null;
                    Map<String, Object> source = video ? null : commands.get(image);
                    if (!video) {
                        if (source == null
                                || number(source, "device_id", 0) != state.deviceId
                                || !"snapshot".equals(source.get("action"))
                                || !state.bootId.equals(source.get("boot_id")))
                            throw new ApiException(
                                    400, "snapshot_command_missing", "快照必须关联该设备的拍照指令");
                        Map<String, Object> media =
                                db.one(
                                        "SELECT content,sha256 FROM gateway_media WHERE id=? AND"
                                                + " device_id=?",
                                        image,
                                        state.deviceId);
                        if (media != null) {
                            existing = (byte[]) media.get("content");
                            existingDigest = (String) media.get("sha256");
                        }
                    } else {
                        if (!state.videoEnabled)
                            throw new ApiException(400, "video_not_enabled", "视频预览未开启");
                        FrameStore.Frame frame = frames.latest(state.deviceId, false);
                        if (frame != null && image.equals(frame.imageId)) {
                            existing = frame.jpeg();
                            existingDigest = frame.sha256;
                        }
                    }
                    if (existing != null) {
                        if (!digest.equals(existingDigest)
                                || existing.length != total
                                || !Arrays.equals(
                                        chunk,
                                        Arrays.copyOfRange(
                                                existing,
                                                index * chunkSize,
                                                index * chunkSize + chunk.length)))
                            throw new ApiException(
                                    400, "duplicate_chunk_conflict", "重复图片分片与已保存内容冲突");
                        store.save(state);
                        return ack(identity, input, true);
                    }
                    db.execute(
                            "DELETE FROM gateway_uploads WHERE device_id=? AND kind=? AND"
                                    + " updated_at<?",
                            state.deviceId,
                            kind,
                            Database.timestamp(clock.instant().minusSeconds(120)));
                    Map<String, Object> upload =
                            db.one(
                                    "SELECT * FROM gateway_uploads WHERE device_id=? AND kind=?",
                                    state.deviceId,
                                    kind);
                    if (index == 0 && (upload == null || !image.equals(upload.get("image_id")))) {
                        Map<String, Object> metadata = object(input.get("metadata"));
                        if (compactAscii(metadata)
                                        .getBytes(java.nio.charset.StandardCharsets.US_ASCII)
                                        .length
                                > 1024)
                            throw new ApiException(
                                    400, "invalid_image_metadata", "首片需要不超过1024字节的metadata");
                        if (metadata.get("location") != null)
                            FirmwareProtocol.location(object(metadata.get("location")));
                        db.execute(
                                "DELETE FROM gateway_uploads WHERE device_id=? AND kind=?",
                                state.deviceId,
                                kind);
                        upload =
                                db.one(
                                        "INSERT INTO"
                                            + " gateway_uploads(device_id,kind,image_id,boot_id,total_bytes,chunk_count,chunk_size,sha256,image_metadata,content,updated_at)"
                                            + " VALUES (?,?,?,?,?,?,?,?,?::jsonb,?,?) RETURNING *",
                                        state.deviceId,
                                        kind,
                                        image,
                                        state.bootId,
                                        total,
                                        count,
                                        chunkSize,
                                        digest,
                                        write(metadata),
                                        new byte[0],
                                        Database.timestamp(clock.instant()));
                    }
                    if (upload == null
                            || !image.equals(upload.get("image_id"))
                            || !state.bootId.equals(upload.get("boot_id"))
                            || total != number(upload, "total_bytes", 0)
                            || count != number(upload, "chunk_count", 0)
                            || chunkSize != number(upload, "chunk_size", 0)
                            || !digest.equals(upload.get("sha256")))
                        throw new ApiException(400, "image_upload_conflict", "图片组装不存在或布局冲突");
                    byte[] content = (byte[]) upload.get("content");
                    int offset = index * chunkSize;
                    if (offset < content.length) {
                        if (offset + chunk.length > content.length
                                || !Arrays.equals(
                                        chunk,
                                        Arrays.copyOfRange(content, offset, offset + chunk.length)))
                            throw new ApiException(400, "duplicate_chunk_conflict", "重复分片内容冲突");
                    } else if (offset == content.length) {
                        byte[] combined = Arrays.copyOf(content, content.length + chunk.length);
                        System.arraycopy(chunk, 0, combined, offset, chunk.length);
                        content = combined;
                    } else throw new ApiException(400, "out_of_order_chunk", "图片分片不能跳片");
                    boolean complete = content.length == total;
                    if (complete) {
                        if (!digest.equals(LegacyCryptography.sha256(content))
                                || (content[0] & 255) != 255
                                || (content[1] & 255) != 216
                                || (content[content.length - 2] & 255) != 255
                                || (content[content.length - 1] & 255) != 217)
                            throw new ApiException(
                                    400, "jpeg_checksum_or_format_error", "JPEG首尾或SHA256校验失败");
                        if (!video) {
                            db.execute(
                                    "INSERT INTO"
                                        + " gateway_media(id,device_id,sha256,content,image_metadata,created_at)"
                                        + " VALUES (?,?,?,?,?::jsonb,?)",
                                    image,
                                    state.deviceId,
                                    digest,
                                    content,
                                    write(upload.get("image_metadata")),
                                    Database.timestamp(clock.instant()));
                            commands.receipt(source, "completed", "image_uploaded");
                        } else {
                            byte[] jpeg = content;
                            Map<String, Object> metadata =
                                    copy(object(upload.get("image_metadata")));
                            String generation = frames.generation(state.deviceId);
                            db.afterCommit(
                                    () ->
                                            frames.publish(
                                                    state.deviceId,
                                                    image,
                                                    jpeg,
                                                    digest,
                                                    metadata,
                                                    sourceAge,
                                                    generation));
                        }
                        db.execute(
                                "DELETE FROM gateway_uploads WHERE device_id=? AND kind=?",
                                state.deviceId,
                                kind);
                    } else
                        db.execute(
                                "UPDATE gateway_uploads SET content=?,updated_at=? WHERE"
                                        + " device_id=? AND kind=?",
                                content,
                                Database.timestamp(clock.instant()),
                                state.deviceId,
                                kind);
                    store.save(state);
                    return ack(identity, input, complete);
                });
    }

    private static Map<String, Object> ack(
            GatewayEngine.Identity identity, Map<String, Object> input, boolean complete) {
        return map(
                "device_code",
                identity.device().get("device_code"),
                "device_type",
                identity.device().get("device_type"),
                "boot_id",
                input.get("boot_id"),
                "request_seq",
                input.get("request_seq"),
                "nonce",
                input.get("nonce"),
                "image_id",
                input.get("image_id"),
                "chunk_index",
                input.get("chunk_index"),
                "complete",
                complete);
    }
}
