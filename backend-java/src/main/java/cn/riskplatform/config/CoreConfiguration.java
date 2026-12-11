package cn.riskplatform.config;

import cn.riskplatform.audit.AuditLog;
import cn.riskplatform.diagnostics.*;
import cn.riskplatform.domain.*;
import cn.riskplatform.gateway.*;
import cn.riskplatform.media.*;
import cn.riskplatform.persistence.Database;
import cn.riskplatform.persistence.SchemaMigrations;
import cn.riskplatform.realtime.DomainEvents;
import cn.riskplatform.realtime.RealtimeSocketHub;
import cn.riskplatform.security.*;

import com.zaxxer.hikari.*;

import org.springframework.context.annotation.*;

import java.nio.file.Path;
import java.time.Clock;
import java.util.Set;

@Configuration(proxyBeanMethods = false)
public class CoreConfiguration {
    @Bean
    public Clock clock() {
        return Clock.systemUTC();
    }

    @Bean
    public DebugBuffer businessMonitor(Clock clock, PlatformSettings settings) {
        DebugBuffer buffer = new DebugBuffer(clock);
        buffer.listener(
                "http",
                settings.get(
                        "RISK_BUSINESS_HOST", settings.get("BUSINESS_GATEWAY_HOST", "0.0.0.0")),
                settings.port("RISK_BUSINESS_PORT", settings.port("BUSINESS_GATEWAY_PORT", 8082)),
                !Set.of("false", "0")
                        .contains(
                                settings.get("BUSINESS_GATEWAY_ENABLED", "true")
                                        .toLowerCase(java.util.Locale.ROOT)));
        return buffer;
    }

    @Bean(destroyMethod = "close")
    public DebugReceiver debugReceiver(Clock clock) {
        return new DebugReceiver(new DebugBuffer(clock));
    }

    @Bean
    public PlatformSettings settings() {
        return new PlatformSettings(
                Path.of(System.getProperty("risk.project-root", ".")).toAbsolutePath().normalize(),
                System.getenv());
    }

    @Bean(destroyMethod = "close")
    public HikariDataSource dataSource(PlatformSettings settings) {
        var connection = settings.database();
        HikariConfig config = new HikariConfig();
        config.setJdbcUrl(connection.url());
        config.setUsername(connection.user());
        config.setPassword(connection.password());
        config.setPoolName("risk-platform");
        config.setMaximumPoolSize(12);
        config.setMinimumIdle(0);
        config.setConnectionTimeout(5000);
        config.setValidationTimeout(3000);
        config.setInitializationFailTimeout(-1);
        String schema = settings.get("RISK_DATABASE_SCHEMA", "public");
        if (!schema.matches("[a-z][a-z0-9_]{0,62}"))
            throw new IllegalArgumentException("Invalid database schema configuration");
        config.setConnectionInitSql(new SchemaMigrations().connectionInitSql(schema));
        config.addDataSourceProperty("connectTimeout", "5");
        config.addDataSourceProperty("ApplicationName", "risk-platform-java");
        return new HikariDataSource(config);
    }

    @Bean
    public Database database(HikariDataSource source) {
        return new Database(source);
    }

    @Bean
    public LegacyCryptography cryptography(PlatformSettings settings, Clock clock) {
        return new LegacyCryptography(settings.secret(), settings.bindingKey(), clock);
    }

    @Bean
    public AuthenticationService authentication(
            Database db, LegacyCryptography crypto, Clock clock, AuditLog audit) {
        return new AuthenticationService(db, crypto, clock, audit);
    }

    @Bean
    public AuditLog audit(Database db) {
        return new AuditLog(db);
    }

    @Bean
    public DeviceRepository devices(Database db) {
        return new DeviceRepository(db);
    }

    @Bean
    public AccountService accounts(Database db, AuditLog audit) {
        return new AccountService(db, audit);
    }

    @Bean
    public EventService events(Database db, AuditLog audit, Clock clock, DomainEvents events) {
        return new EventService(db, audit, clock, events);
    }

    @Bean
    public DomainEvents domainEvents(Database db, Clock clock) {
        return new DomainEvents(db, clock);
    }

    @Bean
    public PositionStore positions(Database db, DeviceRepository devices, Clock clock) {
        return new PositionStore(db, devices, clock);
    }

    @Bean
    public SetupProof setupProof(Clock clock) {
        return new SetupProof(clock);
    }

    @Bean
    public RuntimeIdentity runtimeIdentity() {
        return new RuntimeIdentity();
    }

    @Bean
    public FrameStore frames(Clock clock) {
        return new FrameStore(clock);
    }

    @Bean
    public UdpVideoReceiver udpVideoReceiver(FrameStore frames) {
        return new UdpVideoReceiver(frames);
    }

    @Bean
    public VideoTelemetry videoTelemetry() {
        return new VideoTelemetry();
    }

    @Bean(destroyMethod = "close")
    public AppVideoRelay appVideoRelay(
            Database db,
            AuthenticationService auth,
            GatewayEngine gateway,
            GatewayStore store,
            RuntimeIdentity runtime,
            FrameStore frames,
            VideoTelemetry telemetry,
            Clock clock,
            DebugBuffer monitor) {
        return new AppVideoRelay(
                db, auth, gateway, store, runtime, frames, telemetry, clock, monitor);
    }

    @Bean(destroyMethod = "close")
    public VideoTransportRuntime videoTransportRuntime(
            UdpVideoReceiver receiver,
            AppVideoRelay app,
            PlatformSettings settings,
            DebugBuffer monitor) {
        return new VideoTransportRuntime(receiver, app, settings, monitor);
    }

    @Bean
    public GatewayStore gatewayStore(Database db, RuntimeIdentity runtime) {
        return new GatewayStore(db, runtime);
    }

    @Bean
    public TargetProtocol targets(Database db, DeviceRepository devices) {
        return new TargetProtocol(db, devices);
    }

    @Bean
    public CommandQueue commands(Database db, TargetProtocol targets, Clock clock, AuditLog audit) {
        return new CommandQueue(db, targets, clock, audit);
    }

    @Bean
    public CooperationService cooperation(
            Database db,
            TargetProtocol targets,
            CommandQueue commands,
            RuntimeIdentity runtime,
            Clock clock,
            AuditLog audit) {
        return new CooperationService(db, targets, commands, runtime, clock, audit);
    }

    @Bean(destroyMethod = "close")
    public GatewayMaintenance gatewayMaintenance(
            Database db,
            DeviceRepository devices,
            GatewayStore gateways,
            CooperationService cooperation,
            CommandQueue commands,
            RuntimeIdentity runtime) {
        return new GatewayMaintenance(db, devices, gateways, cooperation, commands, runtime);
    }

    @Bean
    public GatewayEngine gateway(
            Database db,
            DeviceRepository devices,
            GatewayStore store,
            TargetProtocol targets,
            CommandQueue commands,
            CooperationService cooperation,
            RuntimeIdentity runtime,
            LegacyCryptography crypto,
            Clock clock,
            AuditLog audit,
            DomainEvents events,
            PositionStore positions,
            AlarmService alarms,
            FrameStore frames,
            UdpVideoReceiver udpVideo,
            VideoTelemetry telemetry) {
        return new GatewayEngine(
                db,
                devices,
                store,
                targets,
                commands,
                cooperation,
                runtime,
                crypto,
                clock,
                audit,
                events,
                positions,
                alarms,
                frames,
                udpVideo,
                telemetry);
    }

    @Bean
    public MediaUploads mediaUploads(
            Database db,
            GatewayEngine gateway,
            GatewayStore store,
            CommandQueue commands,
            FrameStore frames,
            Clock clock) {
        return new MediaUploads(db, gateway, store, commands, frames, clock);
    }

    @Bean
    public DeviceAdministration deviceAdministration(
            Database db,
            DeviceRepository devices,
            GatewayStore gateways,
            CommandQueue commands,
            CooperationService cooperation,
            FrameStore frames,
            RuntimeIdentity runtime,
            LegacyCryptography crypto,
            PositionStore positions,
            AlarmService alarms,
            AuditLog audit,
            DomainEvents events,
            Clock clock) {
        return new DeviceAdministration(
                db,
                devices,
                gateways,
                commands,
                cooperation,
                frames,
                runtime,
                crypto,
                positions,
                alarms,
                audit,
                events,
                clock);
    }

    @Bean
    public BindingService bindings(
            Database db,
            DeviceRepository devices,
            DeviceAdministration administration,
            AuditLog audit,
            RealtimeSocketHub sockets) {
        return new BindingService(db, devices, administration, audit, sockets);
    }

    @Bean
    public TriangleService triangles(
            Database db,
            DeviceRepository devices,
            AuditLog audit,
            DomainEvents events,
            AlarmService alarms,
            Clock clock) {
        return new TriangleService(db, devices, audit, events, alarms, clock);
    }

    @Bean
    public AppDeviceService appDevices(
            Database db,
            GatewayEngine gateway,
            GatewayStore store,
            TargetProtocol targets,
            CooperationService cooperation,
            CommandQueue commands,
            DeviceRepository devices,
            PositionStore positions,
            BindingService bindings,
            LegacyCryptography crypto,
            RuntimeIdentity runtime,
            Clock clock) {
        return new AppDeviceService(
                db,
                gateway,
                store,
                targets,
                cooperation,
                commands,
                devices,
                positions,
                bindings,
                crypto,
                runtime,
                clock);
    }

    @Bean
    public DeploymentProjection deploymentProjection(
            Database db,
            DeviceRepository devices,
            GatewayStore store,
            TargetProtocol targets,
            CommandQueue commands,
            CooperationService cooperation,
            LegacyCryptography crypto,
            RuntimeIdentity runtime,
            Clock clock) {
        return new DeploymentProjection(
                db, devices, store, targets, commands, cooperation, crypto, runtime, clock);
    }

    @Bean
    public AppDeploymentService appDeployments(
            Database db,
            GatewayEngine gateway,
            GatewayStore store,
            TargetProtocol targets,
            DeviceRepository devices,
            CooperationService cooperation,
            DeploymentProjection projection,
            LegacyCryptography crypto,
            Clock clock) {
        return new AppDeploymentService(
                db, gateway, store, targets, devices, cooperation, projection, crypto, clock);
    }

    @Bean
    public ConeOperations coneOperations(
            Database db,
            DeviceRepository devices,
            AuditLog audit,
            DomainEvents events,
            Clock clock) {
        return new ConeOperations(db, devices, audit, events, clock);
    }

    @Bean
    public ConeMeasurements coneMeasurements(
            Database db,
            ConeOperations operations,
            DeviceAdministration administration,
            AlarmService alarms,
            Clock clock) {
        return new ConeMeasurements(db, operations, administration, alarms, clock);
    }

    @Bean
    public AppRecords appRecords(
            Database db,
            GatewayEngine gateway,
            EventService events,
            AuditLog audit,
            FrameStore frames,
            GatewayStore gateways,
            RuntimeIdentity runtime,
            Clock clock) {
        return new AppRecords(db, gateway, events, audit, frames, gateways, runtime, clock);
    }

    @Bean
    public AppCommands appCommands(
            Database db,
            GatewayEngine gateway,
            GatewayStore store,
            AppDeviceService app,
            CommandQueue commands,
            RuntimeIdentity runtime,
            Clock clock) {
        return new AppCommands(db, gateway, store, app, commands, runtime, clock);
    }

    @Bean
    public AlarmService alarms(
            Database db,
            DeviceRepository devices,
            AuditLog audit,
            DomainEvents events,
            Clock clock,
            PlatformSettings settings) {
        return new AlarmService(db, devices, audit, events, clock, settings);
    }

    @Bean(destroyMethod = "close")
    public AlarmMaintenance alarmMaintenance(
            Database db,
            DeviceRepository devices,
            AlarmService alarms,
            DomainEvents events,
            PlatformSettings settings) {
        return new AlarmMaintenance(db, devices, alarms, events, settings);
    }

    @Bean
    public AppPositionService appPositions(
            Database db,
            DeviceRepository devices,
            PositionStore store,
            AlarmService alarms,
            DomainEvents events,
            RuntimeIdentity runtime) {
        return new AppPositionService(db, devices, store, alarms, events, runtime);
    }

    @Bean(destroyMethod = "close")
    public RealtimeSocketHub realtime(
            AuthenticationService auth,
            Database db,
            DomainEvents events,
            Clock clock,
            PlatformSettings settings) {
        return new RealtimeSocketHub(auth, db, events, clock, settings);
    }
}
