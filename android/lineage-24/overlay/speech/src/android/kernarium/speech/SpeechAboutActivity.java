// SPDX-License-Identifier: Apache-2.0
package android.kernarium.speech;

import android.app.Activity;
import android.os.Bundle;

/** The page Android's speech settings open for this engine: its label and one paragraph. */
public final class SpeechAboutActivity extends Activity {
    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        setContentView(R.layout.speech_about);
    }
}
