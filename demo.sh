#!/usr/bin/env bash
# PeachTree OS - Quick Demo
# Shows the AI-powered features in action

echo "🌳 PeachTree OS - Proof of Concept Demo"
echo "========================================"
echo ""
echo "This demo shows:"
echo "  1. Command history tracking & learning"
echo "  2. Pattern detection"
echo "  3. Automatic tool generation"
echo ""
echo "Press Enter to continue..."
read

echo ""
echo "📊 Step 1: Analyzing your bash history..."
echo "=========================================="
python3 src/ai_engine/command_tracker.py
echo ""
echo "Press Enter to continue..."
read

echo ""
echo "🔧 Step 2: Generating custom tools from patterns..."
echo "==================================================="
python3 src/tools/tool_generator.py
echo ""
echo "Press Enter to see generated tools..."
read

echo ""
echo "✨ Step 3: Your generated tools:"
echo "================================"
if [ -d "$HOME/.peachtree/tools" ]; then
    echo ""
    for tool in ~/.peachtree/tools/*.sh; do
        if [ -f "$tool" ]; then
            echo "📄 $(basename $tool)"
            echo "---"
            head -7 "$tool" | tail -5
            echo ""
        fi
    done
else
    echo "⚠️  No tools generated yet"
fi

echo ""
echo "📦 Step 4: Installation"
echo "======================="
echo ""
echo "To install these tools, run:"
echo "  bash ~/.peachtree/install_tools.sh"
echo ""
echo "This will copy them to ~/.local/bin (already in your PATH)"
echo ""

echo "✅ Demo Complete!"
echo ""
echo "🚀 What you just saw:"
echo "  ✓ AI learned from your bash history"
echo "  ✓ Detected frequent command patterns"
echo "  ✓ Auto-generated custom tools"
echo "  ✓ Created installer for easy deployment"
echo ""
echo "🌟 This is just the beginning!"
echo ""
echo "Next steps:"
echo "  1. Try the interactive shell: python3 src/shell/demo_shell.py"
echo "  2. View the vision: cat VISION.md"
echo "  3. Check the code: ls -R src/"
echo ""
