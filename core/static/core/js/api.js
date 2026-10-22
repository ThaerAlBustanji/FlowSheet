/*
 * Small helpers for calling FlowSheet's JSON endpoints.
 */
(function (root) {
  "use strict";

  // Resolves to {ok, status, data}; data is null when the body is not JSON.
  // Rejects only on network failure or abort.
  function requestJson(url, options) {
    return fetch(url, options).then(function (response) {
      return response
        .json()
        .catch(function () {
          return null;
        })
        .then(function (data) {
          return { ok: response.ok, status: response.status, data: data };
        });
    });
  }

  function errorMessage(result, fallback) {
    if (result.data && typeof result.data.error === "string") {
      return result.data.error;
    }
    if (result.status === 403) {
      return "Your session has expired. Reload the page and try again.";
    }
    if (result.status === 413) {
      return "The file is too large to upload.";
    }
    return fallback;
  }

  root.FlowSheetApi = {
    requestJson: requestJson,
    errorMessage: errorMessage,
    NETWORK_ERROR: "Could not reach the server. Check your connection and try again.",
  };
})(window);
