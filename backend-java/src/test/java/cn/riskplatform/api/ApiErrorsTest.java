package cn.riskplatform.api;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

import cn.riskplatform.common.ApiException;

import org.junit.jupiter.api.Test;
import org.springframework.mock.env.MockEnvironment;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.bind.annotation.*;

class ApiErrorsTest {
    @RestController
    static class Probe {
        @GetMapping({"/api/v1/error-probe", "/device/error-probe"})
        public void denied() {
            throw new ApiException(401, "TOKEN_INVALID", "登录凭证无效");
        }

        @PostMapping("/api/v1/error-probe")
        public void invalid() {
            throw ApiException.invalid("缺少必填字段");
        }

        @PostMapping("/api/v1/extra-fields")
        public void extraFields() {
            throw ApiException.undefinedFields();
        }
    }

    private final MockMvc http =
            MockMvcBuilders.standaloneSetup(new Probe())
                    .setControllerAdvice(new ApiErrors(new MockEnvironment()))
                    .build();

    @Test
    void authenticationFailurePreservesTheLegacyBearerChallenge() throws Exception {
        http.perform(get("/api/v1/error-probe"))
                .andExpect(status().isUnauthorized())
                .andExpect(header().string("WWW-Authenticate", "Bearer"))
                .andExpect(header().string("Cache-Control", "no-store"))
                .andExpect(jsonPath("$.error.code").value("TOKEN_INVALID"));
    }

    @Test
    void wrongMethodReturnsSupportedMethods() throws Exception {
        http.perform(delete("/api/v1/error-probe"))
                .andExpect(status().isMethodNotAllowed())
                .andExpect(header().string("Allow", org.hamcrest.Matchers.containsString("GET")))
                .andExpect(jsonPath("$.error.code").value("HTTP_405"));
    }

    @Test
    void firmwareRetainsItsOwnErrorEnvelope() throws Exception {
        http.perform(get("/device/error-probe?device_code=ERROR-M-001"))
                .andExpect(status().isUnauthorized())
                .andExpect(header().doesNotExist("WWW-Authenticate"))
                .andExpect(jsonPath("$.error").value("TOKEN_INVALID"))
                .andExpect(jsonPath("$.device_code").value("ERROR-M-001"));
    }

    @Test
    void webRetainsPydanticValidationStatusAndCode() throws Exception {
        http.perform(post("/api/v1/error-probe"))
                .andExpect(status().isUnprocessableEntity())
                .andExpect(jsonPath("$.error.code").value("VALIDATION_ERROR"));
    }

    @Test
    void appRetainsAdapterValidationStatusAndCode() throws Exception {
        MockEnvironment environment = new MockEnvironment();
        environment.setActiveProfiles("business");
        MockMvc app =
                MockMvcBuilders.standaloneSetup(new Probe())
                        .setControllerAdvice(new ApiErrors(environment))
                        .build();
        for (String path : new String[] {"/api/v1/error-probe", "/api/v1/extra-fields"})
            app.perform(post(path))
                    .andExpect(status().isBadRequest())
                    .andExpect(jsonPath("$.error.code").value("bad_request"));
    }
}
