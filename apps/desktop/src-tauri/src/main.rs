#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn provider_authorization(raw: &str) -> Result<tauri::Url, &'static str> {
    let url = tauri::Url::parse(raw).map_err(|_| "Invalid authorization URL.")?;
    let provider = match (url.host_str(), url.path()) {
        (Some("github.com"), "/login/oauth/authorize") => "github",
        (Some("gitlab.com"), "/oauth/authorize") => "gitlab",
        _ => return Err("Unsupported authorization provider."),
    };
    if url.scheme() != "https" || url.port().is_some() || !url.username().is_empty()
        || url.password().is_some() || url.fragment().is_some() || raw.len() > 4096
    {
        return Err("Invalid authorization URL.");
    }
    let mut fields = std::collections::BTreeMap::new();
    for (key, value) in url.query_pairs() {
        if !matches!(key.as_ref(), "client_id" | "redirect_uri" | "state" | "scope" | "response_type"
            | "code_challenge" | "code_challenge_method") || fields.insert(key, value).is_some()
        {
            return Err("Unexpected authorization parameters.");
        }
    }
    let callback = fields.get("redirect_uri").and_then(|value| tauri::Url::parse(value).ok());
    let expected_path = format!("/api/v1/account-authorization/{provider}/callback");
    let valid_callback = callback.is_some_and(|uri| {
        let loopback = uri.scheme() == "http"
            && matches!(uri.host_str(), Some("127.0.0.1" | "localhost" | "[::1]"));
        (uri.scheme() == "https" || loopback) && uri.path() == expected_path && uri.username().is_empty()
            && uri.password().is_none() && uri.query().is_none() && uri.fragment().is_none()
    });
    let get = |key| fields.get(key).map(|value| value.as_ref()).unwrap_or("");
    if get("response_type") != "code" || get("code_challenge_method") != "S256"
        || get("state").len() != 43 || get("code_challenge").len() != 43 || get("client_id").is_empty()
        || !valid_callback
    {
        return Err("Incomplete authorization parameters.");
    }
    drop(fields);
    Ok(url)
}

#[tauri::command]
fn open_provider_authorization(url: String) -> Result<(), &'static str> {
    let url = provider_authorization(&url)?;
    #[cfg(windows)]
    {
        use std::ptr::null;

        #[link(name = "shell32")]
        extern "system" {
            fn ShellExecuteW(hwnd: isize, operation: *const u16, file: *const u16,
                             parameters: *const u16, directory: *const u16, show: i32) -> isize;
        }
        let destination: Vec<u16> = url.as_str().encode_utf16().chain([0]).collect();
        // Give Windows only a validated HTTPS destination. There are no shell arguments or credentials.
        let operation = [111, 112, 101, 110, 0];
        if unsafe { ShellExecuteW(0, operation.as_ptr(), destination.as_ptr(), null(), null(), 1) } <= 32 {
            return Err("Windows could not open the system browser.");
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        let _ = url;
        Err("System browser authorization is available on the Windows desktop build.")
    }
}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![open_provider_authorization])
        .setup(|app| {
            let window = &app.config().app.windows[0];
            let dev_origin = if cfg!(feature = "custom-protocol") {
                None
            } else {
                app.config().build.dev_url.as_ref().map(|url| url.origin())
            };
            tauri::WebviewWindowBuilder::from_config(app, window)?
                .on_navigation(move |url| {
                    let app_origin = url.origin().ascii_serialization();
                    matches!(app_origin.as_str(), "http://tauri.localhost" | "https://tauri.localhost")
                        || (url.scheme() == "tauri" && url.host_str() == Some("localhost"))
                        || dev_origin.as_ref().is_some_and(|origin| *origin == url.origin())
                })
                .on_new_window(|_, _| tauri::webview::NewWindowResponse::Deny)
                .build()?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running MercurivOps desktop");
}

#[cfg(test)]
mod tests {
    use super::provider_authorization;

    #[test]
    fn limits_native_browser_open_to_provider_pkce_authorization() {
        let random = "A".repeat(43);
        let valid = format!("https://github.com/login/oauth/authorize?client_id=fixture&response_type=code&state={random}&code_challenge={random}&code_challenge_method=S256&redirect_uri=http%3A%2F%2F127.0.0.1%3A8100%2Fapi%2Fv1%2Faccount-authorization%2Fgithub%2Fcallback");
        assert!(provider_authorization(&valid).is_ok());
        assert!(provider_authorization(&valid.replace("github.com", "example.org")).is_err());
        assert!(provider_authorization(&valid.replace("https://", "file://")).is_err());
        assert!(provider_authorization(&valid.replace("S256", "plain")).is_err());
        assert!(provider_authorization(&format!("{valid}&code=should-not-open")).is_err());
        assert!(provider_authorization(&format!("{valid}&state={random}")).is_err());
    }
}
