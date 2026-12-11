#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    tauri::Builder::default()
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
