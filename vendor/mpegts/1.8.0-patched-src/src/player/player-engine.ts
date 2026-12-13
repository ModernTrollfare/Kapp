/* Kapp modification notice (2026-11-16): changed from mpegts.js 1.8.0
 * for multi-audio selection and playback/stream handling.
 * See ../../KAPP-CHANGES.md for the upstream revision and file inventory.
 * Original copyright and Apache-2.0 terms are retained.
 */
/*
 * Copyright (C) 2023 zheng qian. All Rights Reserved.
 *
 * @author zheng qian <xqq@xqq.im>
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import type MediaInfo from "../core/media-info";

export default interface PlayerEngine {
    destroy(): void;
    on(event: string, listener: (...args: any[]) => void): void;
    off(event: string, listener: (...args: any[]) => void): void;
    attachMediaElement(mediaElement: HTMLMediaElement): void;
    detachMediaElement(): void;
    load(): void;
    unload(): void;
    play(): Promise<void>;
    pause(): void;
    seek(seconds: number): void;
    selectAudioTrack(index: number): boolean;
    readonly mediaInfo: MediaInfo | undefined;
    readonly statisticsInfo: any | undefined;
    readonly audioTracks: any[] | undefined;
}
