// YuKongA, oplus-connect-gui @ 69e2472 (MIT, see LICENSE-YuKongA).
/// Match the captured official offer wire details that the phone depends on:
/// port 9 instead of RFC 8843 bundle-only placeholders, and no `rtcp-mux-only`.
/// The mids stay exactly as generated; transceivers are matched by mid when the
/// local description is applied, and candidates carry that mid as `id`.
pub(crate) fn normalize_offer(sdp: &str) -> String {
    let mut lines = Vec::new();
    let mut source = sdp.lines().map(|line| line.trim_end_matches('\r'));
    while let Some(line) = source.next() {
        if line == "a=bundle-only" || line == "a=rtcp-mux-only" {
            continue;
        }
        if line == "a=ice-options:trickle" {
            // Captured official offer advertises renomination as well.
            lines.push("a=ice-options:trickle renomination".to_string());
            continue;
        }
        if let Some(rest) = line.strip_prefix("m=") {
            let mut parts = rest.split_whitespace();
            let bundled = source
                .clone()
                .take_while(|line| !line.starts_with("m="))
                .any(|line| line == "a=bundle-only");
            if let (Some(kind), Some("0"), true) = (parts.next(), parts.next(), bundled) {
                let mut rewritten = format!("m={kind} 9");
                for part in parts {
                    rewritten.push(' ');
                    rewritten.push_str(part);
                }
                lines.push(rewritten);
                continue;
            }
        }
        lines.push(line.to_string());
    }
    patch_audio_section(&mut lines);
    let mut text = lines.join("\r\n");
    text.push_str("\r\n");
    text
}

/// Match the jointly tested Opus parameters and extension set of the official offer.
fn patch_audio_section(lines: &mut Vec<String>) {
    const EXTMAPS: [&str; 6] = [
        "a=extmap:1 urn:ietf:params:rtp-hdrext:ssrc-audio-level",
        "a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time",
        "a=extmap:3 http://www.webrtc.org/experiments/rtp-hdrext/abs-capture-time",
        "a=extmap:4 http://www.webrtc.org/experiments/rtp-hdrext/odmf-audio-timing",
        "a=extmap:5 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01",
        "a=extmap:6 urn:ietf:params:rtp-hdrext:sdes:mid",
    ];
    const FMTP: &str = "a=fmtp:111 minptime=10;sr=48000;stereo=1;useinbandfec=0";

    let mut start = 0;
    while start < lines.len() {
        let mut end = start + 1;
        while end < lines.len() && !lines[end].starts_with("m=") {
            end += 1;
        }
        if lines[start].starts_with("m=audio ")
            && lines[start..end]
                .iter()
                .any(|line| line.starts_with("a=mid:"))
            && lines[start..end]
                .iter()
                .any(|line| line.starts_with("a=rtpmap:111 "))
        {
            for index in (start..end).rev() {
                if lines[index].starts_with("a=extmap:") || lines[index].starts_with("a=fmtp:111 ")
                {
                    lines.remove(index);
                    end -= 1;
                }
            }
            let rtpmap = start
                + lines[start..end]
                    .iter()
                    .position(|line| line.starts_with("a=rtpmap:111 "))
                    .unwrap();
            lines[rtpmap] = "a=rtpmap:111 opus/48000/2".to_string();
            lines.insert(rtpmap + 1, FMTP.to_string());
            end += 1;
            let mid = start
                + lines[start..end]
                    .iter()
                    .position(|line| line.starts_with("a=mid:"))
                    .unwrap();
            lines.splice(
                mid + 1..mid + 1,
                EXTMAPS.iter().map(|line| (*line).to_string()),
            );
            end += EXTMAPS.len();
        }
        start = end;
    }
}

/// Ordered `a=mid:` values of the local offer, used to answer ICE candidates
/// with the mid the phone expects in `id`.
pub(crate) fn offer_mids(sdp: &str) -> Vec<String> {
    sdp.lines()
        .filter_map(|line| line.trim_end_matches('\r').strip_prefix("a=mid:"))
        .map(|mid| mid.trim().to_string())
        .collect()
}
