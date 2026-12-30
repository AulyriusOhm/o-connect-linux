use super::OShare;
use crate::{Action, Echo, Page, Theme, button};
use gpui::{Context, div, prelude::*, px, rgb};
use serde_json::{Value, json};

const MAX_BYTES: usize = 16_384;

#[derive(Default)]
pub(super) enum Clipboard {
    #[default]
    Idle,
    Preview(String),
    Pending,
    Message(String),
}

impl OShare {
    pub fn clear_clipboard(&mut self) {
        self.clipboard = Clipboard::Idle;
    }

    fn target(&self) -> Option<(&str, u64)> {
        let device = self.status["device"]
            .as_str()
            .filter(|s| !s.trim().is_empty())?;
        Some((device, self.status["session"].as_u64()?))
    }

    pub fn can_preview(&self) -> bool {
        self.target().is_some() && matches!(self.clipboard, Clipboard::Idle | Clipboard::Message(_))
    }

    pub fn preview(&mut self, text: Option<String>) {
        self.clipboard = match text {
            Some(text) if text.len() > MAX_BYTES => {
                Clipboard::Message("Texte trop long : 16 384 octets maximum.".into())
            }
            Some(text) if !text.trim().is_empty() => Clipboard::Preview(text),
            _ => Clipboard::Message("Copiez d’abord du texte sur ce PC.".into()),
        };
    }

    pub fn confirm_clipboard(&mut self) {
        let Clipboard::Preview(text) = &self.clipboard else {
            return;
        };
        let Some((device, session)) = self.target() else {
            self.clear_clipboard();
            return;
        };
        self.send(json!({"clipboard":text,"device":device,"session":session}));
        self.clipboard = if self.error.is_empty() {
            Clipboard::Pending
        } else {
            Clipboard::Message(self.error.clone())
        };
    }

    pub(super) fn clipboard_result(&mut self, event: &Value) {
        if matches!(self.clipboard, Clipboard::Pending)
            && event["device"] == self.status["device"]
            && event["session"] == self.status["session"]
            && let Some(message) = event["clipboard_result"].as_str()
        {
            self.clipboard = Clipboard::Message(message.to_owned());
        }
    }

    pub fn clipboard_view(&self, t: Theme, cx: &mut Context<Echo>) -> impl IntoElement + use<> {
        let body = div()
            .flex()
            .flex_col()
            .items_center()
            .gap_3()
            .w_full()
            .max_w(px(520.));
        let Some((device, _)) = self.target() else {
            return body
                .child("Connectez votre téléphone en Wi-Fi depuis l’accueil pour envoyer du texte.")
                .child(button(
                    "Aller à l’accueil",
                    Action::Go(Page::Welcome),
                    false,
                    t,
                    cx,
                ));
        };
        let body = body.child(format!("Destinataire : {}", self.phone().unwrap_or(device)));
        match &self.clipboard {
            Clipboard::Preview(text) => body
                .child(format!("Aperçu · {} octets", text.len()))
                .child(
                    div()
                        .id("clipboard-preview")
                        .w_full()
                        .max_h(px(200.))
                        .overflow_y_scroll()
                        .text_left()
                        .bg(rgb(t.side))
                        .rounded_lg()
                        .p_3()
                        .child(text.clone()),
                )
                .child(button(
                    "Confirmer l’envoi",
                    Action::ConfirmClipboard,
                    true,
                    t,
                    cx,
                ))
                .child(button("Annuler", Action::CancelClipboard, false, t, cx)),
            Clipboard::Pending => body.child("Envoi en cours…"),
            state => {
                let mut body = body;
                if let Clipboard::Message(message) = state {
                    body = body.child(message.clone());
                }
                body.child("Texte uniquement, 16 384 octets maximum. Rien n’est envoyé avant confirmation.")
                    .child(button("Aperçu du presse-papiers", Action::PreviewClipboard, true, t, cx))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn connected() -> (OShare, async_channel::Receiver<Value>) {
        let (tx, rx) = async_channel::bounded(1);
        (
            OShare {
                tx: Some(tx),
                status: json!({"device":"A","session":123}),
                ..Default::default()
            },
            rx,
        )
    }

    #[test]
    fn only_confirmed_snapshot_is_sent_once() {
        let (mut service, rx) = connected();
        for invalid in [None, Some(" \n".into()), Some("é".repeat(8192) + "a")] {
            service.preview(invalid);
            service.confirm_clipboard();
            assert!(rx.is_empty());
        }
        let text = "é".repeat(8192);
        service.preview(Some(text.clone()));
        assert!(rx.is_empty());
        service.update_status(json!({"device":"A","session":123,"alerts":true}));
        service.confirm_clipboard();
        assert_eq!(
            rx.try_recv().unwrap(),
            json!({"clipboard":text,"device":"A","session":123})
        );
        service.confirm_clipboard();
        assert!(rx.is_empty());
        for (device, session) in [("B", 123), ("A", 124)] {
            service.clipboard_result(
                &json!({"clipboard_result":"Erreur","device":device,"session":session}),
            );
            assert!(matches!(service.clipboard, Clipboard::Pending));
        }
        service.clipboard_result(&json!({"clipboard_result":"Envoyé","device":"A","session":123}));
        assert!(matches!(service.clipboard, Clipboard::Message(ref msg) if msg == "Envoyé"));
    }

    #[test]
    fn session_change_and_window_close_discard_preview_without_disconnect() {
        let (mut service, rx) = connected();
        for status in [
            json!({"device":"A","session":124}),
            json!({"device":"B","session":124}),
        ] {
            service.preview(Some("secret".into()));
            service.update_status(status);
            service.confirm_clipboard();
            assert!(matches!(service.clipboard, Clipboard::Idle));
        }
        service.preview(Some("secret".into()));
        service.close_window(true);
        service.confirm_clipboard();
        assert!(rx.is_empty() && !rx.is_closed());
    }
}
