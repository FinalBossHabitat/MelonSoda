PYTHON_CONFIG ?= python3-config
PCM_EXTENSION = audio/_pcm$(shell $(PYTHON_CONFIG) --extension-suffix)

.PHONY: native
native: $(PCM_EXTENSION)

$(PCM_EXTENSION): audio/pcm.cpp
	$(CXX) -O3 -Wall -Wextra -std=c++17 -fPIC -shared $(shell $(PYTHON_CONFIG) --includes) $< -o $@
