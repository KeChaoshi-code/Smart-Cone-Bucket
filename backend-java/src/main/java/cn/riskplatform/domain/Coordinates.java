package cn.riskplatform.domain;

/** Same GCJ display-coordinate transform as the existing App contract. */
public final class Coordinates {
    public record Point(double longitude, double latitude) {}

    private Coordinates() {}

    public static Point toWgs84(double longitude, double latitude) {
        if (!mainland(longitude, latitude)) return new Point(longitude, latitude);
        double x = longitude, y = latitude;
        for (int i = 0; i < 12; i++) {
            Point current = toGcj02(x, y);
            double dx = current.longitude - longitude, dy = current.latitude - latitude;
            x -= dx;
            y -= dy;
            if (Math.max(Math.abs(dx), Math.abs(dy)) < 1e-9) break;
        }
        return new Point(x, y);
    }

    public static Point toGcj02(double longitude, double latitude) {
        if (!mainland(longitude, latitude)) return new Point(longitude, latitude);
        double x = longitude - 105, y = latitude - 35, p = Math.PI;
        double common = (20 * Math.sin(6 * x * p) + 20 * Math.sin(2 * x * p)) * 2 / 3;
        double dy =
                -100
                        + 2 * x
                        + 3 * y
                        + .2 * y * y
                        + .1 * x * y
                        + .2 * Math.sqrt(Math.abs(x))
                        + common;
        dy += (20 * Math.sin(y * p) + 40 * Math.sin(y / 3 * p)) * 2 / 3;
        dy += (160 * Math.sin(y / 12 * p) + 320 * Math.sin(y * p / 30)) * 2 / 3;
        double dx =
                300 + x + 2 * y + .1 * x * x + .1 * x * y + .1 * Math.sqrt(Math.abs(x)) + common;
        dx += (20 * Math.sin(x * p) + 40 * Math.sin(x / 3 * p)) * 2 / 3;
        dx += (150 * Math.sin(x / 12 * p) + 300 * Math.sin(x / 30 * p)) * 2 / 3;
        double radians = latitude / 180 * p;
        double magic = 1 - .00669342162296594323 * Math.pow(Math.sin(radians), 2),
                root = Math.sqrt(magic);
        return new Point(
                longitude + dx * 180 / (6378245 / root * Math.cos(radians) * p),
                latitude + dy * 180 / (6378245 * (1 - .00669342162296594323) / (magic * root) * p));
    }

    private static boolean mainland(double longitude, double latitude) {
        return 73.66 < longitude && longitude < 135.05 && 3.86 < latitude && latitude < 53.55;
    }
}
